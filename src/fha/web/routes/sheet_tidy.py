"""Tidy my tab (plan docs/plans/tab-order.md §0.5, §0.6; TO-4b): order the owner's
tab C, LW, RW, D, G and tidy its rows' text, then keep it in order.

The preview fetches the Yahoo roster afresh (the services' caller contract) and
re-reads the sheet; it dispatches no automatic check alongside. It shows the
plan's reasons, or its changes, pinned lines and cells, and signs the plan's
digest. The confirm (POST) fetches Yahoo afresh again and calls "Tidy and keep
in order" (``confirm_tidy``) or, for a tab already in order, "Keep in order"
(``keep_in_order``); the services re-read, re-plan and refuse on a different
digest; the token signs the digest with the preview's ``consent_rev``, so a
withdrawal after the preview leaves consent off (TO-R5 finding 1). Each result
is judged on its code, never on ``ok``: a written result with a code
(``ordering_unverified``, ``binding_changed``) is not a success.

Admin's "Keep my tab in order" switch can only turn consent off; only a Tidy
confirm turns it on. Turning it off works with arranging disabled (the safe
direction); the Tidy page and its confirm don't.

Hygiene (SPEC §4a): only parsed fields reach the page. The spreadsheet ID goes to
the services, which store its hash; it is never rendered or logged.
"""

from __future__ import annotations

import logging
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

from fha.domain.sheet_update import TabLayout, TabRow
from fha.services import sheet_tidy
from fha.services.settings import SettingsError
from fha.services.sheet_auto import record_manual_attempt_outcome
from fha.services.sheet_tidy import (
    DISABLED,
    TidyPreview,
    confirm_tidy,
    keep_in_order,
    preview_tidy,
)
from fha.services.sheet_update import WriteResult
from fha.sources.league_sheet.models import LeagueSheetError
from fha.storage.repository import RepositoryError
from fha.web.app import render, services
from fha.web.auth import same_origin
from fha.web.data import NO_DATA, page_data
from fha.web.routes.admin import MAX_FLASH, _back, _flash, _short, _signer

router = APIRouter()
log = logging.getLogger(__name__)

TIDY_SALT = "fha-sheet-tidy-v1"
TIDY_MAX_AGE = 600  # seconds: a preview older than this must be looked at again
PAGE = "/admin/sheet/tidy"
OFF = f"{DISABLED.capitalize()}."
NO_LIVE_SHEET = (
    "Tidy my tab needs the live sheet with writing on (LEAGUE_SHEET_ID and FHA_SHEET_WRITE=1)."
)
TOO_OLD = "That preview is too old: check it again."
KEEP_HINT = "Tap Keep in order below to keep it that way."
Action = Literal["tidy", "keep"]


def pinned_rows(rows: tuple[TabRow, ...], layout: TabLayout | None) -> list[TabRow]:
    """The nameless salary lines (buyouts): counted rows that aren't slots, so
    arranging leaves them where they are (the planner's rule, plan §0.4)."""
    blank = set(layout.blank_rows) if layout is not None else set()
    return [r for r in rows if r.counted and not r.name and r.row not in blank]


def outcome(result: WriteResult, action: Action) -> tuple[str, str]:
    """The flash for a confirm's result, keyed on its code (plan §5: never on
    ``ok``). A success has no code and no failed release; anything else is an
    error worded by the service. A confirm whose re-read is already in order saves
    no consent, so it points at "Keep in order", which the new preview offers."""
    if result.code is not None or result.release_failed:
        return "error", result.message
    if result.kind == "written":
        return "ok", result.message
    if result.kind == "up_to_date":
        return "ok", result.message if action == "keep" else f"{result.message} {KEEP_HINT}"
    return "error", result.message


@router.get(PAGE, response_class=HTMLResponse)
async def tidy_page(request: Request) -> HTMLResponse:
    svc = services(request)
    request.state.suppress_sheet_auto = True  # no automatic check alongside (plan §5, TO-4)
    if not sheet_tidy.enabled():
        return _page(request, error=OFF)
    if svc.sheet is None or svc.sheet_writer is None or svc.spreadsheet_id is None:
        return _page(request, error=NO_LIVE_SHEET)
    try:  # Yahoo as it is now: the plan must follow today's roster
        data = await page_data(request, force=True)
    except NO_DATA as e:
        return _page(request, error=f"No Yahoo data yet ({type(e).__name__}).")
    except SettingsError:
        return _page(request, error="The stored rating settings are invalid (Admin).")
    if data.cached.refresh_error is not None:  # the stored snapshot, maybe not today's
        return _page(
            request,
            error="Your Yahoo roster couldn't be checked just now "
            f"({data.cached.refresh_error}). Try again in a minute.",
        )
    try:
        shown = await preview_tidy(
            svc.repo, svc.clock, svc.sheet, data.view.snapshot, svc.spreadsheet_id
        )
    except LeagueSheetError as e:
        return _page(request, error=f"The sheet couldn't be read just now ({e}).")
    except RepositoryError as e:
        log.warning("the Tidy preview's storage failed (%s)", e.summary)
        return _page(request, error="The app's storage failed. Try again.")
    update = shown.update
    plan = update.plan if update is not None else None
    signed = shown.digest is not None and plan is not None and plan.ok
    return _page(
        request,
        shown=shown,
        tab=update.sync.tab if update is not None else None,
        plan=plan,
        pinned=pinned_rows(update.sync.rows, update.sync.layout) if update is not None else [],
        token=_confirmer(request).dumps(_signed(shown)) if signed else None,
        yahoo_ago=data.refreshed_label,
    )


@router.post(PAGE)
async def tidy_confirm(
    request: Request, token: str = Form(), action: str = Form("tidy")
) -> RedirectResponse:
    svc = services(request)
    if not sheet_tidy.enabled():
        return _back_here(request, "error", f"Nothing was written: {DISABLED}.")
    if svc.sheet is None or svc.sheet_writer is None or svc.spreadsheet_id is None:
        raise HTTPException(404)
    if action not in ("tidy", "keep"):
        raise HTTPException(400)
    try:
        signed = _confirmer(request).loads(token, max_age=TIDY_MAX_AGE)
    except BadSignature:  # tampered, or expired
        return _back_here(request, "error", TOO_OLD)
    if (unsigned := _unsigned(signed)) is None:  # an old or malformed shape
        return _back_here(request, "error", TOO_OLD)
    expected, consent_rev = unsigned
    try:  # Yahoo as it is now: the services re-plan against it
        data = await page_data(request, force=True)
    except NO_DATA as e:
        return _back_here(
            request, "error", f"Nothing was written: no Yahoo data ({type(e).__name__})."
        )
    except SettingsError:
        return _back_here(
            request, "error", "Nothing was written: the stored rating settings are invalid."
        )
    if data.cached.refresh_error is not None:
        return _back_here(
            request,
            "error",
            "Nothing was written: your Yahoo roster couldn't be checked just now "
            f"({data.cached.refresh_error}). Try again in a minute.",
        )
    snapshot = data.view.snapshot
    if action == "keep":
        result = await keep_in_order(
            svc.repo, svc.clock, svc.sheet, snapshot, svc.spreadsheet_id, expected, consent_rev
        )
    else:
        result = await confirm_tidy(
            svc.repo,
            svc.clock,
            svc.sheet,
            svc.sheet_writer,
            snapshot,
            svc.spreadsheet_id,
            expected,
            consent_rev,
        )
        await record_manual_attempt_outcome(svc.repo, svc.clock, result, "arrange")
    kind, text = outcome(result, "keep" if action == "keep" else "tidy")
    return _back_here(request, kind, text)


@router.post(f"{PAGE}/consent")
async def consent_off(
    request: Request, checked: str | None = Form(None, alias="enabled")
) -> RedirectResponse:
    """Admin's "Keep my tab in order" switch: off only. Turning it on happens only
    through a Tidy confirm, so a request to turn it on is refused and changes
    nothing. Works with arranging disabled (the safe direction)."""
    svc = services(request)
    if not same_origin(request):
        raise HTTPException(403)
    if checked is not None:
        raise HTTPException(400)
    try:
        withdrawn = await sheet_tidy.withdraw_consent(svc.repo)
    except RepositoryError as e:
        log.warning("Keep my tab in order couldn't be turned off (%s)", e.summary)
        return _back(
            request,
            "error",
            "Keep my tab in order couldn't be turned off: the app's storage failed. Try again.",
            anchor="sheet",
        )
    text = "Keep my tab in order is off." if withdrawn else "Keep my tab in order was already off."
    return _back(request, "ok", text, anchor="sheet")


def _signed(shown: TidyPreview) -> dict[str, Any]:
    """The token's payload: the plan's digest and the preview's ``consent_rev``."""
    rev = shown.update.consent_rev if shown.update is not None else 0
    return {"digest": shown.digest, "consent_rev": rev}


def _unsigned(payload: object) -> tuple[str, int] | None:
    """The digest and ``consent_rev`` a token signed, or None for any other shape."""
    if not isinstance(payload, dict) or set(payload) != {"digest", "consent_rev"}:
        return None
    digest, rev = payload["digest"], payload["consent_rev"]
    if not isinstance(digest, str) or type(rev) is not int:
        return None
    return digest, rev


def _confirmer(request: Request) -> URLSafeTimedSerializer:
    secret = request.app.state.context.settings.session_secret
    return URLSafeTimedSerializer(secret, salt=TIDY_SALT)


def _back_here(request: Request, kind: str, text: str) -> RedirectResponse:
    flash = _signer(request).dumps({"kind": kind, "text": _short(text, MAX_FLASH)})
    return RedirectResponse(f"{PAGE}?{urlencode({'flash': flash})}", status_code=303)


def _page(request: Request, **values: Any) -> HTMLResponse:
    flash = _flash(request, request.query_params.get("flash"))
    return render(
        request,
        "sheet_tidy.html",
        active="admin",
        title="Tidy my tab",
        flash=flash,
        **{"token": None, "plan": None, "pinned": [], **values},
    )
