"""Tidying the owner's tab, and consent to keep it in order (plan
docs/plans/tab-order.md §0.5, §0.6; TO-4a). The services only: the page is TO-4b.

- ``preview_tidy``: the arrange plan from one fresh read, signed by a digest
  that covers ``kind``, the edits, rebinds and refusals, and the identities
  (the spreadsheet's hash, the tab's title and Google ``sheet_id``, the team,
  the tab's ``tab_rev``).
- ``confirm_tidy`` ("Tidy and keep in order"): re-reads and re-plans, refuses
  on a digest mismatch, writes through ``write_arrange``, and saves consent in
  the rebinds' own update, so only on a full success.
- ``keep_in_order`` (a tab already in order): the same re-read and digest, then
  consent, with no Google write, in the same update that checks every final
  key (plan tab-order §0.9, F2): no confirm can land between the two.
- ``consent_holds``, ``consent_held`` (Admin's, on its snapshot), ``consent_may_hold``
  (a stored copy's) and ``withdraw_consent``; ``consent_for`` and
  ``identity_holds`` for the automatic arrange (``sheet_auto``, §0.7).

Consent lives in the tab-bindings document beside the tab's ``tab_rev``, so it
is saved by one compare-and-set that also checks the binding it was given for:
the identity's team and ``tab_rev`` are the arrange snapshot's binding.
Rebinding another tab leaves it standing (plan tab-order §0.9). A withdrawal
bumps the document's ``consent_rev``, and both manual saves add consent only
while it still holds the preview's value (signed in the confirm token), so a
confirm in flight never turns consent back on (``consent_withdrawn``). The
automatic arrange's last check reads consent and requires its plan's
``consent_rev``, so it sends nothing after a withdrawal; the withdrawal also
bumps the write generation, a second guard (TO-R4 findings 1, 2; TO-R5).
Every entry point but the withdrawal refuses while ``ARRANGE_ENABLED`` is False:
turning consent off is always allowed. The spreadsheet ID itself is never
stored, only its SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, replace
from typing import Any, cast

from fha.services import sheet_arrange
from fha.services.clock import Clock
from fha.services.documents import update_document
from fha.services.league_sheet import (
    COLLECTION,
    CONSENT,
    CONSENT_REV,
    TAB_BINDINGS,
    Bindings,
    holds,
    move_row_bindings,
    tab_rev,
)
from fha.services.sheet_arrange import ArrangeUpdate, prepare_arrange, write_arrange
from fha.services.sheet_update import (
    BLOCKED,
    WriteJournal,
    WriteResult,
    _storage_failed,
    bump_generation,
)
from fha.sources.league_sheet.models import LeagueSheetError, ParsedSheet
from fha.sources.league_sheet.source import LeagueSheetSource
from fha.sources.league_sheet.writer import BeforePost, LeagueSheetWriter
from fha.sources.yahoo.models import LeagueSnapshot
from fha.storage.repository import Repository, RepositoryError

log = logging.getLogger(__name__)

DISABLED = "ordering isn't enabled yet"
CHANGED = "the tab or your roster changed since the preview. Check the new preview."
WITHDRAWN = "Keep my tab in order was turned off meanwhile, so it stays off"


def spreadsheet_hash(spreadsheet_id: str) -> str:
    """What is stored for the spreadsheet: its ID's SHA-256, never the ID."""
    return hashlib.sha256(spreadsheet_id.encode()).hexdigest()


@dataclass(frozen=True)
class Identity:
    """What consent and the digest are bound to (§0.5)."""

    spreadsheet: str  # spreadsheet_hash of the configured sheet
    tab: str
    sheet_id: int  # Google's tab ID, from the fresh read
    team_key: str
    tab_rev: int  # the tab's, from the bindings document (§0.9)


@dataclass(frozen=True)
class TidyPreview:
    """The arrange plan and its digest, or why there is none."""

    update: ArrangeUpdate | None
    digest: str | None = None
    consent: bool = False  # consent is stored and holds for this read
    problem: str | None = None
    problem_code: str | None = None


def enabled() -> bool:
    return sheet_arrange.ARRANGE_ENABLED  # read at call time: tests patch it


def digest(update: ArrangeUpdate, identity: Identity) -> str:
    """A SHA-256 of the plan the owner sees and the identities it is for."""
    plan = update.plan
    state = {
        "kind": "arrange",
        "identity": asdict(identity),
        "payroll": update.sync.tab.payroll if update.sync.tab is not None else None,
        "changes": [asdict(c) for c in plan.changes] if plan is not None else None,
        "edits": [asdict(e) for e in plan.edits] if plan is not None else None,
        "rebinds": [asdict(r) for r in plan.rebinds] if plan is not None else None,
        "refusals": list(plan.refusals) if plan is not None else None,
        "problem": update.problem,
    }
    blob = json.dumps(state, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(blob).hexdigest()


# ---------------------------------------------------------------- identities and consent


async def _bindings_doc(repo: Repository) -> dict[str, Any]:
    return await repo.get(COLLECTION, TAB_BINDINGS) or {}


def _identity(
    doc: dict[str, Any], spreadsheet_id: str, sheet: ParsedSheet, tab: str, team_key: str
) -> Identity | None:
    """The identities as they hold now, or None when the tab isn't bound to
    ``team_key`` or has no Google tab ID in ``sheet``."""
    bound = doc.get("entries", {}).get(tab)
    return _identity_of(bound, tab_rev(doc, tab), spreadsheet_id, sheet, tab, team_key)


def _identity_of(
    bound: str | None, rev: int, spreadsheet_id: str, sheet: ParsedSheet, tab: str, team_key: str
) -> Identity | None:
    found = next((t for t in sheet.tabs if t.name == tab), None)
    if found is None or found.sheet_id is None or bound != team_key:
        return None
    return Identity(spreadsheet_hash(spreadsheet_id), tab, found.sheet_id, team_key, rev)


def _stored(doc: dict[str, Any]) -> Identity | None:
    return _record(doc.get(CONSENT))


def _record(consent: dict[str, Any] | None) -> Identity | None:
    if consent is None:
        return None
    return Identity(
        consent["spreadsheet"],
        consent["tab"],
        consent["sheet_id"],
        consent["team_key"],
        consent.get("tab_rev", -1),  # a record from before tab_rev never holds
    )


def _update_identity(spreadsheet_id: str, update: ArrangeUpdate) -> Identity | None:
    """The identities of the plan's read: its tab and Google tab ID, and the binding
    from the arrange's one snapshot (the sync's tab is the one bound to the owner's
    team, so its binding is to that team)."""
    tab, bound = update.sync.tab, update.sync.binding
    if tab is None or tab.sheet_id is None or bound is None:
        return None
    return Identity(
        spreadsheet_hash(spreadsheet_id), tab.name, tab.sheet_id, bound.team_key, bound.tab_rev
    )


async def consent_holds(
    repo: Repository, spreadsheet_id: str, sheet: ParsedSheet, tab: str, team_key: str
) -> bool:
    """Consent is stored and every identity it was given for still holds: the
    configured spreadsheet, the binding's tab, team and ``tab_rev``, and the
    tab's ``sheet_id`` in ``sheet`` (a fresh read)."""
    doc = await _bindings_doc(repo)
    now = _identity(doc, spreadsheet_id, sheet, tab, team_key)
    return now is not None and _stored(doc) == now


def consent_held(
    bindings: Bindings, spreadsheet_id: str, sheet: ParsedSheet, tab: str, team_key: str
) -> bool:
    """``consent_holds`` on a bindings snapshot already read (Admin's): no I/O."""
    bound, rev = bindings.tabs.get(tab), bindings.tab_rev.get(tab, 0)
    now = _identity_of(bound, rev, spreadsheet_id, sheet, tab, team_key)
    return now is not None and _record(bindings.consent) == now


async def consent_may_hold(
    repo: Repository, spreadsheet_id: str, sheet: ParsedSheet, tab: str, team_key: str
) -> bool:
    """``consent_holds``, for a stored copy of the sheet. A copy whose tab has no
    Google tab ID (an Admin ``.xlsx`` upload's) can neither prove nor void consent:
    then the other identities decide (the spreadsheet, the binding's tab, team and
    ``tab_rev``), and a fresh read must check the tab ID before any batch (TO-R4
    finding 3)."""
    found = next((t for t in sheet.tabs if t.name == tab), None)
    if found is None or found.sheet_id is not None:
        return await consent_holds(repo, spreadsheet_id, sheet, tab, team_key)
    doc = await _bindings_doc(repo)
    stored = _stored(doc)
    if stored is None or doc.get("entries", {}).get(tab) != team_key:
        return False
    hoped = Identity(
        spreadsheet_hash(spreadsheet_id), tab, stored.sheet_id, team_key, tab_rev(doc, tab)
    )
    return stored == hoped


class _Consent:
    """Consent for ``identity``, as a change made inside the update that checks every
    final key (``move_row_bindings``): that update writes nothing unless the tab is
    still bound to the snapshot's team at its ``tab_rev``, which ``identity`` carries.
    Consent is added only while the document's ``consent_rev`` is still ``rev`` (the
    preview's, signed in the confirm token): after a withdrawal at any point since
    the preview, the rest of the update still lands, and ``withdrawn`` says consent
    was left off (TO-R4 finding 1, TO-R5 finding 1)."""

    def __init__(self, identity: Identity, since: float, rev: int) -> None:
        self.identity, self.since, self.rev = identity, since, rev
        self.withdrawn = False

    def __call__(self, doc: dict[str, Any]) -> dict[str, Any]:
        self.withdrawn = int(doc.get(CONSENT_REV, 0)) != self.rev  # each try decides anew
        if self.withdrawn:
            return doc
        return {**doc, CONSENT: {**asdict(self.identity), "since": self.since}}


async def consent_for(
    repo: Repository, spreadsheet_id: str, update: ArrangeUpdate
) -> Identity | None:
    """The plan's identities, if consent is stored for exactly them, the document's
    ``consent_rev`` is still the plan's snapshot's (no withdrawal since) and the tab
    is still bound as in that snapshot (the automatic arrange's check, §0.7); else
    None. The automatic arrange's last check before its batch is this read, so a
    withdrawal that completed before it stops the send even if the write
    generation's bump failed (TO-R5 finding 2)."""
    identity = _update_identity(spreadsheet_id, update)
    if identity is None:
        return None
    doc = await _bindings_doc(repo)
    if _stored(doc) != identity or int(doc.get(CONSENT_REV, 0)) != update.consent_rev:
        return None
    if not holds(doc, identity.tab, update.sync.binding):
        return None
    return identity


async def identity_holds(
    repo: Repository, spreadsheet_id: str, sheet: ParsedSheet, identity: Identity
) -> bool:
    """``identity`` still holds now, with the Google tab ID from ``sheet`` (a read
    taken after the write): the last word before the rebinds are persisted."""
    doc = await _bindings_doc(repo)
    return _identity(doc, spreadsheet_id, sheet, identity.tab, identity.team_key) == identity


async def withdraw_consent(repo: Repository) -> bool:
    """Turn "Keep my tab in order" off. True if consent was stored.

    The same update bumps ``consent_rev``, whether or not consent was stored: a
    Tidy confirm previewed before this (a first consent included) then leaves
    consent off, and an automatic arrange planned before it fails its last check,
    which reads consent and its revision just before the batch (TO-R5). When consent
    was stored, the write generation is bumped after, as a second guard: a claimed
    automatic arrange and stale manual writes then fail on the generation. Consent
    is already off if that bump fails: it is logged, not raised (TO-R4 findings 1,
    2)."""

    def withdraw(doc: dict[str, Any] | None) -> dict[str, Any] | None:
        if doc is None:
            return None
        kept = {k: v for k, v in doc.items() if k != CONSENT}
        return {**kept, CONSENT_REV: int(doc.get(CONSENT_REV, 0)) + 1}

    was_stored = False

    def check(doc: dict[str, Any] | None) -> dict[str, Any] | None:
        nonlocal was_stored
        was_stored = doc is not None and CONSENT in doc  # each try decides anew
        return withdraw(doc)

    await update_document(repo, COLLECTION, TAB_BINDINGS, check)
    if was_stored:
        try:
            await bump_generation(repo)
        except RepositoryError as error:
            log.warning(
                "Keep my tab in order is off, but the write generation couldn't be moved (%s)",
                type(error).__name__,
            )
    return was_stored


# ---------------------------------------------------------------- the entry points


async def preview_tidy(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    snapshot: LeagueSnapshot,
    spreadsheet_id: str,
) -> TidyPreview:
    """The Tidy page's plan from one fresh read, and its digest.

    ``snapshot``: a roster fetched fresh (``prepare_arrange``'s contract). A failed
    read (``LeagueSheetError``) or storage failure (``RepositoryError``) is raised
    for the caller to word."""
    if not enabled():
        return TidyPreview(None, problem=DISABLED.capitalize() + ".", problem_code="arrange_off")
    update = await prepare_arrange(repo, clock, source, snapshot)
    if update.problem is not None or update.plan is None:
        return TidyPreview(update, problem=update.problem, problem_code=update.problem_code)
    identity = _update_identity(spreadsheet_id, update)
    if identity is None:
        return TidyPreview(
            update,
            problem="Your tab's binding or its Google tab ID can't be confirmed. Read the "
            "sheet again (Admin).",
            problem_code="problem_identity",
        )
    stored = _stored(await _bindings_doc(repo))
    return TidyPreview(update, digest(update, identity), consent=stored == identity)


async def confirm_tidy(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    snapshot: LeagueSnapshot,
    spreadsheet_id: str,
    expected: str,
    consent_rev: int,
    *,
    before_post: BeforePost | None = None,
    deadline: float | None = None,
) -> WriteResult:
    """ "Tidy and keep in order": re-read, re-plan, and write only the plan whose
    digest is ``expected`` (the preview's), through ``write_arrange``. Consent is
    saved in the rebinds' own update (``write_arrange``'s ``also``), so only on a
    full success (``kind="written"``, no code): never on ``ordering_unverified``, a
    storage failure there, or a tab that turned out already in order. It is saved
    only while the bindings' ``consent_rev`` is still ``consent_rev`` (the
    preview's): a withdrawal since leaves it off (``consent_withdrawn``)."""
    if not enabled():
        return _disabled()
    checked: Identity | None = None
    consent: _Consent | None = None

    async def before_write(update: ArrangeUpdate) -> str | None:
        nonlocal checked, consent
        identity = _update_identity(spreadsheet_id, update)
        if identity is None or digest(update, identity) != expected:
            return "tab_changed"
        # still bound as in the snapshot, just before the write (checked again, with
        # every final key, in the rebinds' update)
        if not holds(await _bindings_doc(repo), identity.tab, update.sync.binding):
            return "tab_changed"
        checked = identity
        consent = _Consent(identity, clock.now(), consent_rev)
        return None

    async def before_rebind(after: ParsedSheet) -> str | None:
        # consent's identities, re-checked on the read-back before the rebinds persist
        held = checked is not None and await identity_holds(repo, spreadsheet_id, after, checked)
        return None if held else "binding_changed"

    def also(doc: dict[str, Any]) -> dict[str, Any]:
        # the rebinds' update runs only after before_write passed, so consent is set
        return cast(_Consent, consent)(doc)

    result = await write_arrange(
        repo,
        clock,
        source,
        writer,
        snapshot,
        by="manual",
        before_write=before_write,
        before_rebind=before_rebind,
        before_post=before_post,
        deadline=deadline,
        also=also,
    )
    if result.kind == "refused" and result.code == "tab_changed":
        return replace(result, message=f"Nothing was written: {CHANGED}")
    if result.kind != "written" or result.code is not None:
        return result
    if consent is not None and consent.withdrawn:
        return replace(result, message=f"{result.message} {WITHDRAWN}.", code="consent_withdrawn")
    return replace(result, message=result.message + " The app will keep it in order.")


async def keep_in_order(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    snapshot: LeagueSnapshot,
    spreadsheet_id: str,
    expected: str,
    consent_rev: int,
) -> WriteResult:
    """ "Keep in order" for a tab already in order: re-read and re-plan to the same
    digest (``expected``, the preview's), then save consent, no Google write, in
    the update that checks every final key against the plan's one snapshot (plan
    tab-order §0.9, F2). A binding changed since that snapshot (a confirm, a
    rebind) saves nothing: ``ordering_unverified``. A withdrawal since the preview
    (``consent_rev``, the preview's) saves nothing: ``consent_withdrawn``."""
    if not enabled():
        return _disabled()
    try:
        blocked = await WriteJournal(repo, "manual", "arrange").blocker(clock.now())
        if blocked is not None:
            return WriteResult("refused", f"Nothing was saved: {BLOCKED[blocked]}.", blocked)
        update = await prepare_arrange(repo, clock, source, snapshot)
    except LeagueSheetError as e:
        return WriteResult(
            "unreadable",
            f"Nothing was saved: the sheet couldn't be read ({e}).",
            "sheet_unreadable",
        )
    except RepositoryError:
        return _storage_failed()
    plan = update.plan
    if update.problem is not None or plan is None:
        return WriteResult("refused", f"Nothing was saved: {update.problem}", update.problem_code)
    if not plan.ok:
        refusal = plan.refusals[0]
        return WriteResult("refused", f"Nothing was saved: {refusal}", "refusal", refusal=refusal)
    identity = _update_identity(spreadsheet_id, update)
    tab = update.sync.tab
    same = identity is not None and digest(update, identity) == expected
    if plan.edits or plan.rebinds or identity is None or tab is None or not same:
        return WriteResult("refused", f"Nothing was saved: {CHANGED}", "tab_changed")
    consent = _Consent(identity, clock.now(), consent_rev)
    try:
        # again after the fresh plan: an attempt may have appeared during the read
        # (TO-R4 finding 4)
        blocked = await WriteJournal(repo, "manual", "arrange").blocker(clock.now())
        if blocked is not None:
            return WriteResult("refused", f"Nothing was saved: {BLOCKED[blocked]}.", blocked)
        conflicts = await move_row_bindings(
            repo,
            tab.name,
            (),
            update.bindings,
            update.hows,
            update.sync.binding,
            finals=update.finals,
            also=consent,
        )
    except RepositoryError:
        return _storage_failed()
    if conflicts:
        return WriteResult("refused", f"Nothing was saved: {CHANGED}", "ordering_unverified")
    if consent.withdrawn:
        return WriteResult("refused", f"Nothing was saved: {WITHDRAWN}.", "consent_withdrawn")
    return WriteResult("up_to_date", f"{tab.name} is in order. The app will keep it in order.")


def _disabled() -> WriteResult:
    return WriteResult("refused", f"Nothing was written: {DISABLED}.", "arrange_off")
