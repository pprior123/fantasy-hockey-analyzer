"""Run a guarded tab update for an unchecked, saved Yahoo generation.

With "Keep my tab in order" on and holding for the owner's tab (plan
docs/plans/tab-order.md §0.7), a check that roster sync has nothing to write
for goes on to arrange the tab: one batch per check, sync first. The arrange
journals as ``auto``/``arrange`` through ``write_arrange`` (its own fresh read,
with ``G0`` read just before it, §0.9) and re-checks the flag, consent and the
generation's eligibility before writing and in the last check before sending.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal, cast

from fha.domain.sheet_update import Change, TabRow
from fha.services import sheet_tidy
from fha.services.clock import Clock
from fha.services.free_agents import row_key
from fha.services.league_sheet import load_league_sheet, load_row_bindings, read_league_sheet
from fha.services.refresh import RefreshService
from fha.services.settings import COLLECTION as CONFIG
from fha.services.sheet_arrange import ArrangeUpdate, write_arrange
from fha.services.sheet_tidy import (
    Identity,
    consent_for,
    consent_holds,
    consent_may_hold,
    identity_holds,
)
from fha.services.sheet_update import (
    BLOCKED,
    WRITE_ATTEMPTS,
    AttemptKind,
    AttemptSource,
    SheetUpdate,
    WriteJournal,
    WriteResult,
    attempt_kind,
    has_unresolved_attempt,
    prepare_update,
    write_update,
)
from fha.sources.league_sheet.models import LeagueSheetError, ParsedSheet, ParsedTab
from fha.sources.league_sheet.source import LeagueSheetSource
from fha.sources.league_sheet.writer import LeagueSheetWriter
from fha.sources.yahoo.models import LeagueSnapshot
from fha.storage.repository import Document, Repository, RepositoryError

AUTO_LOG = "sheet_auto_log"
AUTO_STATE = "sheet_auto_state"
AUTO_SWITCH = "sheet_auto"
LOG_LIMIT = 50
SHEET_MAX_AGE = 24 * 3600
SEND_BUDGET = 35.0
ROSTER_TIMEOUT = 10.0  # the fresh roster read's own limit: the Yahoo client's read timeout
SETTLE_TIMEOUT = 10.0  # after a failed roster read, for a token save it left running
ATTEMPT_PREFIX = "attempt-"
log = logging.getLogger(__name__)

Outcome = Literal["written", "skipped", "failed", "unknown"]

REASONS = {
    **BLOCKED,
    "expired_attempt": "an earlier write's outcome is unknown. Check the tab",
    "no_sheet": "no league sheet has been read yet",
    "problem_no_team": "your team isn't in the Yahoo data",
    "roster_unreadable": "your Yahoo roster couldn't be checked just now",
    "problem_unbound": "no tab is bound to your team yet",
    "problem_unreadable_tab": "your tab couldn't be read",
    "problem_old_sheet": "the stored sheet predates the update feature. Read the sheet again",
    "tab_changed": "the tab or your roster changed during the update",
    "protections_unknown": "the sheet's protections couldn't be checked",
    "others_unprotected": "other tabs are still editable by the app",
    "own_tab_locked": "your tab is protected against the app",
    "guard": "the proposed changes did not pass the write guard",
    "superseded": "the Yahoo snapshot is no longer eligible",
    "switched_off": "automatic updates were switched off during the update",
    "out_of_time": "the time allowed to send the update expired",
    "sheet_unreadable": "the sheet couldn't be read",
    "storage_failed": "the app's storage failed",
    "google_refused": "Google refused the write",
    "not_sent": "the write couldn't be sent",
    "lost_answer": "Google's answer was lost and the result couldn't be verified",
    "unverified": "the write went through but couldn't be verified",
    # arranging the tab (plan tab-order §0.7); a planner's refusal is its own text
    "arrange_off": "ordering isn't enabled yet",
    "consent_off": "Keep my tab in order was switched off or no longer holds for your tab",
    "ordering_unverified": (
        "the order was written but not confirmed: a row's binding changed during the write"
    ),
    "binding_changed": (
        "the order was written but not confirmed: your tab's binding changed during the write"
    ),
    "consent_withdrawn": (
        "the order was written, but Keep my tab in order was switched off during the write, "
        "so it stays off"
    ),
}


@dataclass(frozen=True)
class AutoUpdate:
    at: float
    outcome: Outcome
    code: str | None = None
    reason: str = ""
    source: AttemptSource = "auto"
    changes: tuple[str, ...] = ()
    cells: int = 0
    payroll_after: int | None = None
    attempt_id: str | None = None
    roster_date: str | None = None  # Yahoo's date for the fresh roster the update used
    release_failed: bool = False  # the write generation's claim stays until its deadline
    kind: AttemptKind = "sync"  # "arrange": an ordering write (or its skip)
    moved: int = 0  # an arrange's players whose row changed


async def enabled(repo: Repository) -> bool:
    doc = await repo.get(CONFIG, AUTO_SWITCH)
    return doc is None or doc.get("enabled") is True


async def set_enabled(repo: Repository, value: bool) -> None:
    await repo.put(CONFIG, AUTO_SWITCH, {"enabled": value})


async def checked_generation(repo: Repository) -> float | None:
    doc = await repo.get(AUTO_STATE, "last")
    return None if doc is None else doc.get("fetched_at")


async def mark_checked(repo: Repository, fetched_at: float) -> None:
    await repo.put(AUTO_STATE, "last", {"fetched_at": fetched_at})


async def _ordered_log(repo: Repository) -> list[tuple[str, Document]]:
    entries = await repo.all(AUTO_LOG)
    return sorted(entries.items(), key=lambda item: (item[1]["at"], item[0]), reverse=True)


async def log_entries(repo: Repository) -> list[AutoUpdate]:
    return [
        AutoUpdate(
            at=doc["at"],
            outcome=doc["outcome"],
            code=doc["code"],
            reason=doc["reason"],
            source=doc["source"],
            changes=tuple(doc.get("changes", ())),
            cells=doc["cells"],
            payroll_after=doc.get("payroll_after"),
            attempt_id=doc_id.removeprefix(ATTEMPT_PREFIX)
            if doc_id.startswith(ATTEMPT_PREFIX)
            else None,
            roster_date=doc.get("roster_date"),
            release_failed=doc.get("release_failed", False),
            kind=doc.get("kind", "sync"),
            moved=doc.get("moved", 0),
        )
        for doc_id, doc in await _ordered_log(repo)
    ]


async def _record_log(repo: Repository, result: AutoUpdate) -> None:
    # Recovery needs the outcome under its own attempt ID, even for a repeated skip.
    if result.outcome == "skipped" and result.attempt_id is None:
        entries = await _ordered_log(repo)
        if entries:
            _, latest = entries[0]
            if (latest["outcome"], latest["code"], latest["reason"]) == (
                "skipped",
                result.code,
                result.reason,
            ):
                return
    doc_id = (
        f"{ATTEMPT_PREFIX}{result.attempt_id}"
        if result.attempt_id is not None
        else f"{int(result.at * 1000):013d}-{secrets.token_hex(4)}"
    )
    doc: Document = {
        "at": result.at,
        "outcome": result.outcome,
        "code": result.code,
        "source": result.source,
        "cells": result.cells,
        "reason": result.reason,
    }
    if result.roster_date is not None:
        doc["roster_date"] = result.roster_date
    if result.release_failed:
        doc["release_failed"] = True
    if result.kind == "arrange":
        doc.update(kind="arrange", moved=result.moved)
    if result.outcome == "written":
        doc.update(changes=list(result.changes), payroll_after=result.payroll_after)
    await repo.put(AUTO_LOG, doc_id, doc)
    for older_id, _ in (await _ordered_log(repo))[LOG_LIMIT:]:
        await repo.delete(AUTO_LOG, older_id)


def _unidentified_drops(
    changes: Sequence[Change],
    planned_rows: Sequence[TabRow],
    bindings: Mapping[str, str],
    roster: set[str],
) -> tuple[int, ...]:
    drops = {change.from_row for change in changes if change.action == "drop"}
    rows = [(row.row, row_key(row.name, row.position)) for row in planned_rows if row.row in drops]
    keys = Counter(key for _, key in rows)
    players = Counter(bindings.get(key) for _, key in rows)
    return tuple(
        sorted(
            number
            for number, key in rows
            if (player := bindings.get(key)) is None
            or player in roster
            or keys[key] > 1
            or players[player] > 1
        )[:5]
    )


def _reason(code: str | None, refusal: str | None, unidentified: tuple[int, ...]) -> str:
    if code == "refusal" and refusal is not None:
        return refusal
    if code == "unidentified_drop" and unidentified:
        if len(unidentified) == 1:
            subject = f"row {unidentified[0]} isn't matched to a player who left your roster"
        else:
            numbers = ", ".join(str(number) for number in unidentified)
            subject = f"rows {numbers} aren't matched to distinct players who left your roster"
        return f"{subject}. Check on Update my tab"
    if code is None:
        return ""
    return REASONS.get(code, "the tab couldn't be prepared for writing")


async def auto_update(
    repo: Repository,
    clock: Clock,
    refresh: RefreshService,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    *,
    fetched_at: float,
    started: float,
    spreadsheet_id: str | None = None,
) -> AutoUpdate | None:
    """Check one saved generation and report its automatic update, if any.

    ``spreadsheet_id`` (``LEAGUE_SHEET_ID``) is what consent to keep the tab in
    order is checked against; without it the tab is never arranged."""
    try:
        result = await _run_update(
            repo, clock, refresh, source, writer, fetched_at, started, spreadsheet_id
        )
    except RepositoryError as error:
        log.warning("Automatic sheet update storage failed (%s)", type(error).__name__)
        result = AutoUpdate(clock.now(), "failed", "storage_failed", REASONS["storage_failed"])
    await _save_result(repo, result)
    return result


async def record_manual_attempt_outcome(
    repo: Repository, clock: Clock, result: WriteResult, kind: AttemptKind = "sync"
) -> None:
    """Keep a definite manual result when its journal record had to stay behind."""
    if result.attempt_cleanup_failed and result.attempt_id is not None:
        await _save_result(repo, _write_outcome(clock, result, source="manual", kind=kind))


async def _save_result(repo: Repository, result: AutoUpdate | None) -> None:
    if result is not None:
        try:
            await _record_log(repo, result)
        except RepositoryError as error:
            log.warning("Automatic sheet update log failed (%s)", type(error).__name__)


async def _run_update(
    repo: Repository,
    clock: Clock,
    refresh: RefreshService,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    fetched_at: float,
    started: float,
    spreadsheet_id: str | None,
) -> AutoUpdate | None:
    def skipped(code: str, refusal: str | None = None) -> AutoUpdate:
        return AutoUpdate(clock.now(), "skipped", code, _reason(code, refusal, ()))

    if not await refresh.eligible(fetched_at) or not await enabled(repo):
        return None
    if await checked_generation(repo) == fetched_at:
        return None
    cached = await refresh.load_saved(fetched_at)
    if cached is None:
        return None
    await mark_checked(repo, fetched_at)

    attempts = await repo.all(WRITE_ATTEMPTS)
    if has_unresolved_attempt(attempts, clock.now()):
        return skipped("earlier_unknown")
    for attempt_id, attempt in attempts.items():
        if await repo.get(AUTO_LOG, ATTEMPT_PREFIX + attempt_id) is None:
            await _record_log(
                repo,
                AutoUpdate(
                    clock.now(),
                    "unknown",
                    "expired_attempt",
                    REASONS["expired_attempt"],
                    source=attempt["source"],
                    cells=attempt["cells"],
                    attempt_id=attempt_id,
                    kind=attempt_kind(attempt),
                ),
            )

    # Plan from Yahoo's roster as it is now, never the cached one: a move or a hand
    # fix made since the fetch would otherwise be "corrected" back (2026-11-28).
    try:
        async with asyncio.timeout(ROSTER_TIMEOUT):
            rosters = await refresh.read_rosters(cached.snapshot.settings.league_key)
    except Exception as error:  # any failure skips: no fallback to the cached roster
        log.warning("Automatic sheet update roster read failed (%s)", type(error).__name__)
        # A timeout can land mid-renewal: let the rotated token's save finish before the
        # response, after which the instance may stop (FR-3). Bounded; never raises.
        await refresh.settle_token(SETTLE_TIMEOUT)
        return skipped("roster_unreadable")
    log.info("Automatic sheet update read the Yahoo rosters dated %s", rosters.date)
    snapshot = replace(cached.snapshot, teams=rosters.teams)
    result = await _update_from(
        repo,
        clock,
        refresh,
        source,
        writer,
        snapshot,
        attempts,
        fetched_at,
        started,
        spreadsheet_id,
    )
    return None if result is None else replace(result, roster_date=rosters.date)


async def _update_from(
    repo: Repository,
    clock: Clock,
    refresh: RefreshService,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    snapshot: LeagueSnapshot,
    attempts: Mapping[str, Document],
    fetched_at: float,
    started: float,
    spreadsheet_id: str | None,
) -> AutoUpdate | None:
    """Plan against the sheet from ``snapshot`` (fresh rosters) and write if clean;
    with consent, arrange the tab when sync has nothing to write (§0.7)."""

    def skipped(code: str, refusal: str | None = None) -> AutoUpdate:
        return AutoUpdate(clock.now(), "skipped", code, _reason(code, refusal, ()))

    async def keeping(
        sheet: ParsedSheet, tab: ParsedTab | None, *, stored: bool = False
    ) -> str | None:
        return await _keeping(repo, spreadsheet_id, snapshot, sheet, tab, stored=stored)

    async def arrange(spreadsheet: str) -> AutoUpdate | None:
        return await _arrange(
            repo, clock, refresh, source, writer, snapshot, spreadsheet, fetched_at, started
        )

    # the stored copy has no Google tab ID (an Admin upload's) and the other
    # identities hold: the fresh read settles consent (TO-R4 finding 3)
    unproven: str | None = None
    if not attempts:
        stored = await load_league_sheet(repo)
        if stored is None:
            return skipped("no_sheet")
        sheet, read_at = stored
        if clock.now() - read_at <= SHEET_MAX_AGE:
            preview = await prepare_update(repo, snapshot, sheet)
            if preview.problem_code is not None:
                return skipped(preview.problem_code)
            # no cached "already arranged": with consent, every check reads fresh (§0.7)
            if preview.plan is None or not preview.plan.changes:
                if (hoped := await keeping(sheet, preview.tab, stored=True)) is None:
                    return None
                if preview.tab is not None and preview.tab.sheet_id is None:
                    unproven = hoped
    try:
        sheet = await read_league_sheet(repo, source, clock)
    except LeagueSheetError:
        return AutoUpdate(clock.now(), "failed", "sheet_unreadable", REASONS["sheet_unreadable"])
    for attempt_id in attempts:
        await repo.delete(WRITE_ATTEMPTS, attempt_id)

    preview = await prepare_update(repo, snapshot, sheet, save_disputes=True)
    if preview.problem_code is not None:
        return skipped(preview.problem_code)
    if preview.plan is None:
        return None
    if (preview.plan.refusals or not preview.plan.changes) and (
        spreadsheet := await keeping(sheet, preview.tab)
    ) is not None:
        # with consent, a refusal is logged before the no-change branch, and no
        # arrange is tried; with nothing to write, the tab is arranged
        if preview.plan.refusals:
            return skipped("refusal", preview.plan.refusals[0])
        return await arrange(spreadsheet)
    if not preview.plan.changes:
        # consent was hoped for but not proven: the arrange's own check reports
        # it (consent_off for a recreated tab) and sends nothing
        return None if unproven is None or preview.plan.refusals else await arrange(unproven)
    if preview.plan.refusals:
        return skipped("refusal", preview.plan.refusals[0])
    if not preview.plan.edits:
        return None

    unidentified: tuple[int, ...] = ()
    planned: SheetUpdate | None = None
    mine = snapshot.my_team
    if mine is None:
        return skipped("problem_no_team")
    roster = {entry.player.player_id for entry in mine.roster}

    async def eligibility_issue() -> str | None:
        return await _eligibility_issue(repo, refresh, fetched_at)

    def drops_issue(update: SheetUpdate, bindings: Mapping[str, str]) -> str | None:
        nonlocal unidentified
        if update.plan is None:
            return "tab_changed"
        unidentified = _unidentified_drops(update.plan.changes, update.rows, bindings, roster)
        return "unidentified_drop" if unidentified else None

    async def before_post() -> str | None:
        # The drops again, on the entries as they are now (a row may be disputed since
        # before_write); eligibility stays the last read before the send.
        try:  # write_update checks before_write first, so planned and its tab are set
            update = cast(SheetUpdate, planned)
            bindings = await load_row_bindings(repo, cast(ParsedTab, update.tab).name)
            return drops_issue(update, bindings) or await eligibility_issue()
        except RepositoryError:
            return "storage_failed"

    async def before_write(update: SheetUpdate, bindings: Mapping[str, str]) -> str | None:
        nonlocal planned
        planned = update
        if (issue := drops_issue(update, bindings)) is not None:
            return issue
        if (issue := await eligibility_issue()) is not None:
            return issue
        if has_unresolved_attempt(await repo.all(WRITE_ATTEMPTS), clock.now()):
            return "earlier_unknown"
        return None

    result = await write_update(
        repo,
        clock,
        source,
        writer,
        snapshot,
        preview.digest,
        before_write=before_write,
        before_post=before_post,
        journal=WriteJournal(repo, "auto"),
        deadline=started + SEND_BUDGET,
    )
    return _write_outcome(clock, result, source="auto", unidentified=unidentified)


async def _eligibility_issue(
    repo: Repository, refresh: RefreshService, fetched_at: float
) -> str | None:
    if not await refresh.eligible(fetched_at):
        return "superseded"
    if not await enabled(repo):
        return "switched_off"
    return None


async def _keeping(
    repo: Repository,
    spreadsheet_id: str | None,
    snapshot: LeagueSnapshot,
    sheet: ParsedSheet,
    tab: ParsedTab | None,
    *,
    stored: bool = False,
) -> str | None:
    """The spreadsheet ID, if arranging is on and consent holds for the owner's tab
    in ``sheet`` (may hold, for a ``stored`` copy: ``consent_may_hold``); else None.
    The flag is read first, with no I/O: while it is off nothing else is checked."""
    mine = snapshot.my_team
    if not sheet_tidy.enabled() or spreadsheet_id is None or tab is None or mine is None:
        return None
    check = consent_may_hold if stored else consent_holds
    held = await check(repo, spreadsheet_id, sheet, tab.name, mine.team_key)
    return spreadsheet_id if held else None


async def _arrange(
    repo: Repository,
    clock: Clock,
    refresh: RefreshService,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    snapshot: LeagueSnapshot,
    spreadsheet_id: str,
    fetched_at: float,
    started: float,
) -> AutoUpdate | None:
    """Arrange the owner's tab in this check's one batch (§0.7), from
    ``write_arrange``'s own fresh read (``G0`` just before it, §0.9) and this
    check's fresh roster (no second Yahoo fetch)."""
    planned: ArrangeUpdate | None = None
    checked: Identity | None = None

    async def issue(update: ArrangeUpdate) -> str | Identity:
        """The code refusing the write, or the identities consent holds for."""
        if not sheet_tidy.enabled():
            return "arrange_off"
        if (code := await _eligibility_issue(repo, refresh, fetched_at)) is not None:
            return code
        identity = await consent_for(repo, spreadsheet_id, update)
        return "consent_off" if identity is None else identity

    async def before_write(update: ArrangeUpdate) -> str | None:
        nonlocal planned, checked
        if isinstance(found := await issue(update), str):
            return found
        if has_unresolved_attempt(await repo.all(WRITE_ATTEMPTS), clock.now()):
            return "earlier_unknown"
        planned, checked = update, found
        return None

    async def before_post() -> str | None:
        try:  # write_arrange checks before_write first, so planned is set
            found = await issue(cast(ArrangeUpdate, planned))
        except RepositoryError:
            return "storage_failed"
        return found if isinstance(found, str) else None

    async def before_rebind(after: ParsedSheet) -> str | None:
        held = checked is not None and await identity_holds(repo, spreadsheet_id, after, checked)
        return None if held else "binding_changed"

    result = await write_arrange(
        repo,
        clock,
        source,
        writer,
        snapshot,
        by="auto",
        before_write=before_write,
        before_rebind=before_rebind,
        before_post=before_post,
        deadline=started + SEND_BUDGET,
    )
    return _write_outcome(clock, result, source="auto", kind="arrange")


def _write_outcome(
    clock: Clock,
    result: WriteResult,
    *,
    source: AttemptSource,
    unidentified: tuple[int, ...] = (),
    kind: AttemptKind = "sync",
) -> AutoUpdate | None:
    match result.kind:
        case "up_to_date":
            return None
        case "written":
            outcome: Outcome = "written"
        case "unknown":
            outcome = "unknown"
        case "refused":
            outcome = "skipped"
        case "unreadable" | "rejected":
            outcome = "failed"
    return AutoUpdate(
        clock.now(),
        outcome,
        result.code,
        _reason(result.code, result.refusal, unidentified),
        source=source,
        changes=result.changes,
        cells=result.attempted,
        payroll_after=result.payroll,
        attempt_id=result.attempt_id,
        release_failed=result.release_failed,
        kind=kind,
        moved=result.moved,
    )
