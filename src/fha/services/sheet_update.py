"""The owner's-tab update (SPEC §4a "Writing"): from the league sheet, the Yahoo
roster and the free-agent cap hits to a ``plan_update`` and its digest.

``prepare_update`` matches the sheet's tabs as every screen does (``tab_reports``)
and plans the owner's tab only: the one bound to the team Yahoo marks as the
owner's (``is_owned_by_current_login``). Anything that stops a plan before the
domain can make one (no tab bound, an unrecognized tab, a sheet stored before
this feature) is a ``problem``, said in the owner's words.

The digest names the tab's parsed state, the edits and the owner's ticks. The
confirm re-reads the sheet, recomputes, and writes only if the digest is the one
the preview showed: the plan the owner tapped is the plan written.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, cast

from fha.domain.matcher import Status
from fha.domain.sheet_update import (
    CellEdit,
    GuardError,
    Member,
    RowStatus,
    TabLayout,
    TabRow,
    UpdatePlan,
    guard,
    in_ir_block,
    plan_update,
    row_values,
)
from fha.services.aliases import load_aliases
from fha.services.clock import Clock
from fha.services.documents import update_document
from fha.services.free_agents import load_free_agent_salaries, row_key
from fha.services.league_sheet import (
    COLLECTION,
    RowMatch,
    TabBinding,
    TabReport,
    bind_written_rows,
    load_row_bindings,
    read_league_sheet,
    tab_reports,
)
from fha.sources.league_sheet.grid import parse_a1
from fha.sources.league_sheet.models import LeagueSheetError, ParsedSheet, ParsedTab, SheetRow
from fha.sources.league_sheet.source import LeagueSheetSource
from fha.sources.league_sheet.writer import (
    BeforePost,
    LeagueSheetWriter,
    NotSentError,
    RejectedWriteError,
    UncertainWriteError,
)
from fha.sources.yahoo.models import IR_SLOTS, LeagueSnapshot, Player
from fha.storage.repository import Document, Repository, RepositoryError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewRow:
    """A row awaiting match review, with the roster players it might be."""

    row: int
    name: str
    candidates: tuple[str, ...]


@dataclass(frozen=True)
class SheetUpdate:
    tab: ParsedTab | None
    problem: str | None  # why there's no plan at all; None when there is one
    plan: UpdatePlan | None
    rows: tuple[TabRow, ...] = ()
    layout: TabLayout | None = None
    reviews: tuple[ReviewRow, ...] = ()
    ticked: tuple[int, ...] = ()
    digest: str = ""
    problem_code: str | None = None
    members: tuple[Member, ...] = ()  # the roster the plan was made with
    # The tab's binding the plan was matched under (plan tab-order §0.9): the rows the
    # write adds are bound only while it holds. Not in the digest.
    binding: TabBinding | None = None


async def prepare_update(
    repo: Repository,
    snapshot: LeagueSnapshot,
    sheet: ParsedSheet,
    ticked: Collection[int] = (),
    *,
    save_disputes: bool = False,
) -> SheetUpdate:
    """The plan for the owner's tab from this sheet (new automatic matches persist,
    as on every screen). ``save_disputes``: only when ``snapshot``'s roster and ``sheet``
    were both just read (``tab_reports``)."""
    reports = await tab_reports(
        repo, sheet, snapshot.teams, await load_aliases(repo), save_disputes=save_disputes
    )
    free_agents = await load_free_agent_salaries(repo)
    return build_update(snapshot, sheet, reports, free_agents.aav, ticked)


def build_update(
    snapshot: LeagueSnapshot,
    sheet: ParsedSheet,
    reports: Sequence[TabReport],
    free_agent_aav: Mapping[str, int | None],
    ticked: Collection[int] = (),
) -> SheetUpdate:
    mine = snapshot.my_team
    if mine is None:
        return SheetUpdate(
            None, "Your team isn't in the Yahoo data.", None, problem_code="problem_no_team"
        )
    report = next((r for r in reports if r.team_key == mine.team_key), None)
    if report is None:
        return SheetUpdate(
            None,
            "No tab is bound to your team yet (Admin, Tabs and Yahoo teams).",
            None,
            problem_code="problem_unbound",
        )
    tab = report.tab
    if tab.status != "ok" or tab.payroll is None or tab.payroll_range is None:
        return SheetUpdate(
            tab,
            f"Your tab {tab.name!r} can't be read: {tab.reason}",
            None,
            problem_code="problem_unreadable_tab",
        )
    if tab.name_column is None or tab.salary_column is None or tab.header_row is None:
        return SheetUpdate(
            tab,
            "The stored sheet predates this feature: read the sheet again.",
            None,
            problem_code="problem_old_sheet",
        )
    layout = _layout(tab, tab.payroll_range, tab.header_row, tab.name_column, tab.salary_column)
    rows = tuple(_row(m) for m in report.rows)
    # A named IR row outside the IR block may be a contact line: the plan refuses it by
    # row number, and it is never offered for review here.
    reviews = tuple(
        ReviewRow(m.row.row, m.row.name, tuple(c.candidate.name for c in m.result.candidates))
        for m in report.rows
        if m.result is not None
        and m.result.status in (Status.REVIEW, Status.AMBIGUOUS)
        and (m.row.counted or in_ir_block(m.row.row, layout))
    )
    review_rows = {r.row for r in reviews}
    ticks = tuple(sorted(t for t in set(ticked) if t in review_rows))
    active, ir = _slots(snapshot)
    members = tuple(_member(e.player, e.in_ir_slot, free_agent_aav) for e in mine.roster)
    plan = plan_update(
        rows,
        layout,
        members,
        payroll=tab.payroll,
        tab_cap=tab.cap,
        cap=sheet.cap,
        active_slots=active,
        ir_slots=ir,
        ticked=ticks,
    )
    return SheetUpdate(
        tab,
        None,
        plan,
        rows,
        layout,
        reviews,
        ticks,
        digest(tab, rows, plan, ticks),
        members=members,
        binding=report.binding,
    )


def digest(tab: ParsedTab, rows: Sequence[TabRow], plan: UpdatePlan, ticked: Sequence[int]) -> str:
    """A SHA-256 of what the owner sees: the tab's state, the edits and the ticks. A row's
    ``left`` shows only in the refusals, which are included."""
    state = {
        "tab": tab.name,
        "sheet_id": tab.sheet_id,
        "payroll": tab.payroll,
        "cap": plan.cap,
        "rows": [{k: v for k, v in asdict(r).items() if k != "left"} for r in rows],
        "edits": [asdict(e) for e in plan.edits],
        "refusals": list(plan.refusals),
        "ticked": list(ticked),
    }
    blob = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def _layout(
    tab: ParsedTab, payroll_range: str, header_row: int, name_column: str, salary_column: str
) -> TabLayout:
    start, end = payroll_range.split(":")
    r1, r2 = parse_a1(start)[0], parse_a1(end)[0]
    return TabLayout(
        name_column=name_column,
        position_column=tab.position_column,
        team_column=tab.team_column,
        salary_column=salary_column,
        first_row=r1 + 1 if header_row == r1 else r1,
        last_row=r2,
        header_row=header_row,
        blank_rows=tab.blank_rows,
        empty_ir_rows=tuple(r for r, _ in tab.empty_ir_rows),
        ir_block=tab.ir_block,
    )


def _row(match: RowMatch) -> TabRow:
    status = match.result.status if match.result is not None else None
    kind: RowStatus = (
        "matched"
        if match.player_id is not None
        else ("review" if status in (Status.REVIEW, Status.AMBIGUOUS) else "unmatched")
    )
    return replace(_tab_row(match.row, kind, match.player_id), left=match.left)


def _tab_row(r: SheetRow, kind: RowStatus, player_id: str | None) -> TabRow:
    return TabRow(
        row=r.row,
        name=r.name,
        position=r.position,
        team=r.team,
        salary=r.salary,
        counted=r.counted,
        status=kind,
        player_id=player_id,
        has_formula=r.has_formula,
        negative_salary=r.negative_salary,
    )


def _member(player: Player, in_ir: bool, aav: Mapping[str, int | None]) -> Member:
    return Member(
        player_id=player.player_id,
        first_name=player.first_name,
        last_name=player.last_name,
        full_name=player.name,
        position=player.display_position,
        team=player.nhl_team,
        in_ir=in_ir,
        aav=aav.get(player.player_id),
    )


def _slots(snapshot: LeagueSnapshot) -> tuple[int, int]:
    """The league's slot counts outside IR and in IR (SPEC §1: read at run time)."""
    slots = snapshot.settings.roster_slots
    ir = sum(s.count for s in slots if s.position in IR_SLOTS)
    return sum(s.count for s in slots) - ir, ir


# ---------------------------------------------------------------- the write


WriteKind = Literal["written", "up_to_date", "refused", "unreadable", "rejected", "unknown"]
BeforeWrite = Callable[[SheetUpdate, Mapping[str, str]], Awaitable[str | None]]
AttemptSource = Literal["auto", "manual"]
AttemptKind = Literal["sync", "arrange"]
WRITE_ATTEMPTS = "sheet_write_attempts"
ATTEMPT_SECONDS = 600
# Why an unresolved attempt blocks a write (plan tab-order §0.6), by code.
BLOCKED = {
    "earlier_unknown": "an earlier write's outcome isn't known yet",
    "arrange_unconfirmed": "an ordering write isn't confirmed yet",
    # the write generation's claim and last check (plan tab-order §0.9)
    "write_in_progress": "another write is in progress",
    "write_interrupted": "an earlier write was interrupted: try again",
    "generation_changed": "the tab changed since it was read",
}
# A last-check code that means the write was refused, not that it failed: the
# saved generation or the switch, for an automatic arrange the flag and consent, and a
# row's entry changed under an arrange or an automatic update's drop.
REFUSED_BEFORE_POST = (
    "superseded",
    "switched_off",
    "arrange_off",
    "consent_off",
    "tab_changed",
    "unidentified_drop",
)
# The write generation (plan tab-order §0.9): {"gen", "owner", "deadline"}. Every
# journaled write reads ``gen`` (G0) just before the fresh sheet read it plans from,
# claims it when recording its attempt, and releases it after sending; so a plan is
# sent only if no other write was in flight or finished since its read.
GENERATION = "write_generation"  # in COLLECTION; missing reads as gen 0, no owner
RELEASE_FAILED = (
    f"The app couldn't finish recording this write: other writes wait up to "
    f"{ATTEMPT_SECONDS // 60} minutes."
)


def attempt_kind(attempt: Mapping[str, Any]) -> AttemptKind:
    """The attempt's kind; a record from before kinds existed is a roster sync."""
    return cast(AttemptKind, attempt.get("kind", "sync"))


async def read_generation(repo: Repository) -> int:
    """G0: the write generation now. Read it immediately before the fresh sheet read
    whose plan will be sent (never a preview's)."""
    doc = await repo.get(COLLECTION, GENERATION)
    return 0 if doc is None else int(doc["gen"])


async def _claim(repo: Repository, gen0: int, owner: str, now: float) -> str | None:
    """Claim the generation for ``owner``, or the code refusing it. A live owner
    refuses; an expired one is taken over (owner cleared, ``gen`` bumped) and this
    request still refuses; a ``gen`` other than ``gen0`` refuses."""
    verdict: str | None = None

    def change(doc: Document | None) -> Document | None:
        nonlocal verdict
        doc = doc if doc is not None else {"gen": 0}
        if doc.get("owner") is not None:
            if doc["deadline"] > now:
                verdict = "write_in_progress"
                return None
            verdict = "write_interrupted"
            return {"gen": doc["gen"] + 1}
        if doc["gen"] != gen0:
            verdict = "generation_changed"
            return None
        verdict = None
        return {"gen": gen0 + 1, "owner": owner, "deadline": now + ATTEMPT_SECONDS}

    await update_document(repo, COLLECTION, GENERATION, change)
    return verdict


async def bump_generation(repo: Repository) -> None:
    """Move the write generation on, leaving any owner and its deadline alone: a
    claimed write then fails its last check (``generation_changed``) and sends
    nothing, and its release still ends the claim. A write that read G0 before the
    bump and hasn't claimed yet is refused too; it can be retried (TO-R4 finding 2)."""

    def change(doc: Document | None) -> Document:
        doc = doc if doc is not None else {"gen": 0}
        return {**doc, "gen": doc["gen"] + 1}

    await update_document(repo, COLLECTION, GENERATION, change)


async def _claim_deadline(repo: Repository, gen0: int, owner: str) -> float | None:
    """The deadline of ``owner``'s claim on ``gen0``, or None when it no longer holds
    it. The caller judges the deadline by a clock read after its own last awaited
    check, so a claim expiring during those reads is not held (TO-R2 finding 1,
    TO-R5 finding 2)."""
    doc = await repo.get(COLLECTION, GENERATION)
    if doc is None or doc["gen"] != gen0 + 1 or doc.get("owner") != owner:
        return None
    return float(doc["deadline"])


async def _release(repo: Repository, owner: str) -> bool:
    """End ``owner``'s claim (bump ``gen``, clear the owner) while it still holds it;
    False only if the app's storage failed (a claim taken over is no failure)."""

    def change(doc: Document | None) -> Document | None:
        if doc is None or doc.get("owner") != owner:
            return None
        return {"gen": doc["gen"] + 1}

    try:
        await update_document(repo, COLLECTION, GENERATION, change)
    except RepositoryError as error:
        log.warning("Sheet write generation could not be released (%s)", type(error).__name__)
        return False
    return True


def has_unresolved_attempt(
    attempts: Mapping[str, Mapping[str, Any]],
    now: float,
    *,
    kind: AttemptKind | None = None,
    exclude: str | None = None,
) -> bool:
    """Any attempt (of ``kind``, if given; other than ``exclude``) still before its deadline."""
    return any(
        attempt["deadline"] > now and (kind is None or attempt_kind(attempt) == kind)
        for attempt_id, attempt in attempts.items()
        if attempt_id != exclude
    )


def attempt_blocker(
    kind: AttemptKind,
    attempts: Mapping[str, Mapping[str, Any]],
    now: float,
    *,
    exclude: str | None = None,
    source: AttemptSource = "manual",
) -> str | None:
    """The code refusing a write of ``kind`` by ``source``, or None. An ordering
    write and every automatic write wait for every unresolved attempt (TO-R1 F4);
    a manual roster sync waits only for an ordering one (an unresolved sync attempt
    is the preview's warning, as before)."""
    if kind == "arrange" or source == "auto":
        blocked = has_unresolved_attempt(attempts, now, exclude=exclude)
        return "earlier_unknown" if blocked else None
    blocked = has_unresolved_attempt(attempts, now, kind="arrange", exclude=exclude)
    return "arrange_unconfirmed" if blocked else None


@dataclass(frozen=True)
class WriteJournal:
    repo: Repository
    source: AttemptSource
    kind: AttemptKind = "sync"

    async def record(self, attempt_id: str, at: float, cells: int) -> None:
        await self.repo.put(
            WRITE_ATTEMPTS,
            attempt_id,
            {
                "at": at,
                "deadline": at + ATTEMPT_SECONDS,
                "source": self.source,
                "cells": cells,
                "kind": self.kind,
            },
        )

    async def blocker(self, now: float, exclude: str | None = None) -> str | None:
        attempts = await self.repo.all(WRITE_ATTEMPTS)
        return attempt_blocker(self.kind, attempts, now, exclude=exclude, source=self.source)

    async def clear(self, attempt_id: str) -> bool:
        try:
            await self.repo.delete(WRITE_ATTEMPTS, attempt_id)
        except RepositoryError as error:
            log.warning("Sheet write attempt could not be cleared (%s)", type(error).__name__)
            return False
        return True


@dataclass(frozen=True)
class WriteResult:
    kind: WriteKind
    message: str
    code: str | None = None
    attempted: int = 0
    applied: Literal["yes", "no", "maybe"] = "no"
    payroll: int | None = None
    refusal: str | None = None
    changes: tuple[str, ...] = ()
    attempt_id: str | None = None
    attempt_cleanup_failed: bool = False
    # The write generation's claim couldn't be released: every write waits for its
    # deadline (plan tab-order §0.9).
    release_failed: bool = False
    moved: int = 0  # an arrange's players whose row changed

    @property
    def ok(self) -> bool:
        return self.kind in ("written", "up_to_date")

    @property
    def written(self) -> int:
        return self.attempted if self.applied == "yes" else 0


async def write_update(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    snapshot: LeagueSnapshot,
    expected: str,
    ticked: Collection[int] = (),
    *,
    before_write: BeforeWrite | None = None,
    before_post: BeforePost | None = None,
    journal: WriteJournal | None = None,
    deadline: float | None = None,
) -> WriteResult:
    """Re-read the sheet, recompute the plan, and write it only if it is the one the
    owner saw (``expected`` is the preview's digest) and every other tab is protected
    against the app. Then bind the new rows and read the tab back. Under a
    ``journal``, the send takes part in the write generation (``journaled_write``)."""
    try:
        gen0 = await read_generation(repo)
    except RepositoryError:
        return _storage_failed()
    try:
        sheet = await read_league_sheet(repo, source, clock)
    except LeagueSheetError as e:
        return WriteResult(
            "unreadable",
            f"Nothing was written: the sheet couldn't be read ({e}).",
            "sheet_unreadable",
        )
    except RepositoryError:
        return WriteResult(
            "unreadable", "Nothing was written: the sheet couldn't be stored.", "sheet_unreadable"
        )
    try:
        update = await prepare_update(repo, snapshot, sheet, ticked, save_disputes=True)
    except RepositoryError:
        return _storage_failed()
    plan, tab = update.plan, update.tab
    if update.problem or plan is None or tab is None or update.layout is None:
        return WriteResult("refused", f"Nothing was written: {update.problem}", update.problem_code)
    if plan.up_to_date:
        return WriteResult(
            "up_to_date", f"Nothing to write: {tab.name} already matches your roster."
        )
    if update.digest != expected:
        return WriteResult(
            "refused",
            "Nothing was written: the tab or your roster changed since the preview. "
            "Check the new preview.",
            "tab_changed",
        )
    if not plan.ok:
        refusal = plan.refusals[0]
        return WriteResult("refused", f"Nothing was written: {refusal}", "refusal", refusal=refusal)
    blocked_write = _cleared(sheet, tab, plan.edits, update.rows, update.layout)
    if blocked_write is not None:
        return blocked_write
    if before_write is not None:
        try:
            code = await before_write(update, await load_row_bindings(repo, tab.name))
        except RepositoryError:
            return _storage_failed()
        if code is not None:
            return WriteResult("refused", "Nothing was written: the automatic check refused.", code)
    rows, layout = update.rows, update.layout

    async def settle(after: ParsedSheet | None) -> WriteResult:
        log.info(
            "sheet update written to %s: %s",
            tab.name,
            "; ".join(f"{c.action} {c.name}" for c in plan.changes),
        )
        # Google has the change now: from here on, say so whatever fails
        await bind_written_rows(repo, tab.name, _added_keys(plan, rows, layout), update.binding)
        result = await _read_back(repo, clock, source, snapshot, plan, len(plan.edits), after)
        if result.kind == "written":
            result = replace(result, changes=tuple(f"{c.action} {c.name}" for c in plan.changes))
        return result

    async def send(check: BeforePost | None, on_send: Callable[[], None] | None) -> WriteResult:
        return await _write_and_verify(
            repo,
            clock,
            source,
            writer,
            tab,
            plan.edits,
            settle,
            deadline=deadline,
            before_post=check,
            on_send=on_send,
        )

    if journal is None:
        return await send(before_post, None)
    return await journaled_write(journal, clock, len(plan.edits), before_post, send, gen0=gen0)


Send = Callable[[BeforePost | None, Callable[[], None] | None], Awaitable[WriteResult]]
# After the write landed: check it and say so. Gets the sheet already read after the
# write (a lost answer's check), or None to read it.
Settle = Callable[[ParsedSheet | None], Awaitable[WriteResult]]


async def journaled_write(
    journal: WriteJournal,
    clock: Clock,
    cells: int,
    before_post: BeforePost | None,
    send: Send,
    *,
    gen0: int,
) -> WriteResult:
    """The one helper every journaled write sends through (plan tab-order §0.6, §0.9).

    Send under an attempt record: refused while an unresolved attempt blocks this
    kind (checked again in the last callback before sending, this attempt excluded);
    the record is cleared unless the outcome is unknown after sending. The write
    claims the generation ``gen0`` (``read_generation``, read before the fresh sheet
    read planned from) after recording, must still hold it in the last check, and
    releases it in the ``finally``, whatever the result. The last check runs the
    attempts, then the claim's read, then ``before_post``, and judges the claim's
    deadline by a clock read after that: the caller's check is the last read before
    the send."""
    try:
        blocked = await journal.blocker(clock.now())
    except RepositoryError:
        return _storage_failed()
    if blocked is not None:
        return WriteResult("refused", f"Nothing was written: {BLOCKED[blocked]}.", blocked)

    attempt_id = secrets.token_hex(8)
    post_started = False
    recorded = False
    claimed = False
    cleared = True
    released = True
    result: WriteResult | None = None

    def posting() -> None:
        nonlocal post_started
        post_started = True

    async def last_check() -> str | None:
        # The attempts but this one, then the claim, then the caller's check (the
        # automatic arrange's authoritative consent read), so the caller's read is
        # the last awaited one before the send; the claim's deadline is judged by a
        # clock read after it (TO-R5 finding 2).
        try:
            if (code := await journal.blocker(clock.now(), exclude=attempt_id)) is not None:
                return code
            until = await _claim_deadline(journal.repo, gen0, attempt_id)
        except RepositoryError:
            return "storage_failed"
        if until is None:
            return "generation_changed"
        if before_post is not None and (code := await before_post()) is not None:
            return code
        return None if until > clock.now() else "generation_changed"

    try:
        try:
            await journal.record(attempt_id, clock.now(), cells)
            recorded = True
            claimed = True  # from here, release: a claim whose answer was lost may hold
            refused = await _claim(journal.repo, gen0, attempt_id, clock.now())
        except RepositoryError:
            result = _storage_failed()
        else:
            if refused is not None:
                claimed = False  # nothing was claimed (a takeover cleared the owner)
                result = WriteResult(
                    "refused", f"Nothing was written: {BLOCKED[refused]}.", refused
                )
            else:
                result = await send(last_check, posting)
    finally:
        if not post_started or (result is not None and result.kind != "unknown"):
            cleared = await journal.clear(attempt_id)
        if claimed:
            released = await _release(journal.repo, attempt_id)
    if not released:
        result = replace(
            result,
            message=f"{result.message} {RELEASE_FAILED}",
        )
    return replace(
        result,
        attempt_id=attempt_id if recorded or not cleared else None,
        attempt_cleanup_failed=not cleared,
        release_failed=not released,
    )


def _cleared(
    sheet: ParsedSheet,
    tab: ParsedTab,
    edits: Sequence[CellEdit],
    rows: Sequence[TabRow],
    layout: TabLayout,
) -> WriteResult | None:
    """Why the app may not write ``edits`` to ``tab`` now (every other tab must be
    protected against it, its own open to it, every edit in the allowed cells), or
    None."""
    open_tabs = _unprotected(sheet, tab.name)
    if open_tabs is None:
        return WriteResult(
            "refused",
            "Nothing was written: the sheet's protections couldn't be checked.",
            "protections_unknown",
        )
    if open_tabs:
        names = ", ".join(open_tabs[:4]) + (" …" if len(open_tabs) > 4 else "")
        return WriteResult(
            "refused",
            f"Nothing was written: the app can still edit {len(open_tabs)} other tab(s) "
            f"({names}). Protect them first (Data → Protect sheets and ranges).",
            "others_unprotected",
        )
    if tab.name not in (sheet.editable_tabs or ()):
        return WriteResult(
            "refused",
            f"Nothing was written: {tab.name} is protected against the app. Add the app's "
            f"service account to its protection (Data → Protect sheets and ranges → {tab.name}).",
            "own_tab_locked",
        )
    try:
        guard(edits, rows, layout)
    except GuardError as e:  # a bug: the plan left its own allowed cells
        log.error("sheet update refused by the guard: %s", e)
        return WriteResult("refused", f"Nothing was written: {e}.", "guard")
    return None


def _storage_failed() -> WriteResult:
    return WriteResult(
        "unreadable", "Nothing was written: the app's storage failed.", "storage_failed"
    )


async def _write_and_verify(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    tab: ParsedTab,
    edits: Sequence[CellEdit],
    settle: Settle,
    *,
    deadline: float | None = None,
    before_post: BeforePost | None = None,
    on_send: Callable[[], None] | None = None,
    exact: bool = False,
) -> WriteResult:
    """Send ``edits`` (one batch); after a lost answer, check the cell values alone
    (``_landed``, with ``exact`` salaries for an arrange) and go on only if every new
    cell is there. Then ``settle``."""
    lost: UncertainWriteError | None = None
    try:
        if deadline is None and before_post is None and on_send is None:
            await writer.write(tab, edits)
        else:
            await writer.write(
                tab, edits, deadline=deadline, before_post=before_post, on_send=on_send
            )
    except UncertainWriteError as e:  # Google may have applied it: look before saying
        lost = e
    except RejectedWriteError as e:
        return WriteResult(
            "rejected",
            f"The write failed and nothing was changed ({e}).",
            "google_refused",
            attempted=len(edits),
        )
    except NotSentError as e:
        if e.code == "storage_failed":
            return _storage_failed()
        if e.code in BLOCKED:
            return WriteResult("refused", f"Nothing was written: {BLOCKED[e.code]}.", e.code)
        kind: WriteKind = "refused" if e.code in REFUSED_BEFORE_POST else "rejected"
        return WriteResult(kind, f"The write failed and nothing was changed ({e}).", e.code)
    except LeagueSheetError as e:
        return WriteResult(
            "rejected", f"The write failed and nothing was changed ({e}).", "not_sent"
        )
    written = len(edits)
    try:
        after: ParsedSheet | None = None
        if lost is not None:
            log.warning("sheet update: %s; checking the tab", lost)
            try:
                after = await read_league_sheet(repo, source, clock)
                landed = _landed(after, tab, edits, exact=exact)
            except LeagueSheetError as e:
                return WriteResult(
                    "unknown",
                    f"The write's outcome is unknown ({lost}), and the tab couldn't be read "
                    f"to check ({e}). Check the tab before writing again.",
                    "lost_answer",
                    attempted=written,
                    applied="maybe",
                )
            except RepositoryError as e:  # not "Written": nothing is known yet
                log.warning("checking a lost write, the app's storage failed (%s)", e.summary)
                return WriteResult(
                    "unknown",
                    f"The write's outcome is unknown ({lost}), and the app's storage failed "
                    "while checking. Check the tab before writing again.",
                    "lost_answer",
                    attempted=written,
                    applied="maybe",
                )
            if landed is False:  # Google may still be applying it: not a "no"
                return WriteResult(
                    "unknown",
                    f"Google's answer was lost ({lost}) and the tab shows no change yet, but "
                    "Google may still apply it. Open this page again in a minute before "
                    "writing again.",
                    "lost_answer",
                    attempted=written,
                    applied="maybe",
                )
            if landed is None:
                return WriteResult(
                    "unknown",
                    f"The write's outcome is unknown ({lost}): the tab holds neither the old "
                    "cells nor the new ones. Check the tab.",
                    "lost_answer",
                    attempted=written,
                    applied="maybe",
                )
        result = await settle(after)
        if lost is not None:
            lead = "Google's answer was lost, but the write went through. "
            return replace(result, message=lead + result.message)
        return result
    except RepositoryError as e:
        log.warning("after the sheet write, the app's storage failed (%s)", e.summary)
        return WriteResult(
            "unknown",
            f"Written ({written} cells), but the app's storage failed afterwards. "
            "Check the tab, then read the sheet again (Admin).",
            "unverified",
            attempted=written,
            applied="yes",
        )


def _unprotected(sheet: ParsedSheet, mine: str) -> list[str] | None:
    """The other tabs the app could edit, or None if the sheet doesn't say."""
    if sheet.editable_tabs is None:
        return None
    return [t for t in sheet.editable_tabs if t != mine]


def _added_keys(plan: UpdatePlan, rows: Sequence[TabRow], layout: TabLayout) -> dict[str, str]:
    """Row keys of the rows the plan adds, as the parser will read them back. A cell
    the plan leaves alone (the new value equals the old) keeps the row's value."""
    cells = {r.row: row_values(r, layout) for r in rows}
    for e in plan.edits:
        cells.setdefault(e.row, {})[e.column] = e.new

    def text(row: int, column: str | None) -> str:
        value = cells.get(row, {}).get(column) if column else None
        return " ".join(str(value or "").split())

    return {
        row_key(text(row, layout.name_column), text(row, layout.position_column)): player_id
        for row, player_id in plan.added
    }


def _cell_values(rows: Sequence[TabRow], layout: TabLayout) -> dict[int, dict[str, object]]:
    """The four cells of each row the parser read, and of each row it found blank (all
    four cells, no formula). A row it skipped (no name, say) is absent: unknown, never
    taken as blank. So is a parsed salary cell with no number: it may hold text."""
    values: dict[int, dict[str, object]] = {
        r: dict.fromkeys(layout.columns) for r in (*layout.blank_rows, *layout.empty_ir_rows)
    }
    for r in rows:
        known: dict[str, object] = dict(row_values(r, layout))
        if r.salary is None:
            del known[layout.salary_column]
        values[r.row] = known
    return values


def _landed(
    sheet: ParsedSheet, tab: ParsedTab, edits: Sequence[CellEdit], *, exact: bool = False
) -> bool | None:
    """After a lost answer, from the cell values alone (no matching, no binding
    writes; either kind of write): True if ``tab`` holds every new cell, False if it
    still holds every old one (not applied yet: Google may still apply it), None if
    neither or unknown (the tab gone, recreated or unreadable). ``exact``: compare
    salaries as read, unrounded (``salary_exact``; an arrange), not rounded (a sync)."""
    after = next((t for t in sheet.tabs if t.name == tab.name), None)
    if (
        after is None
        or after.sheet_id != tab.sheet_id
        or after.status != "ok"
        or after.payroll is None
        or after.payroll_range is None
        or after.header_row is None
        or after.name_column is None
        or after.salary_column is None
    ):
        return None
    layout = _layout(
        after, after.payroll_range, after.header_row, after.name_column, after.salary_column
    )
    values = _cell_values(tuple(_tab_row(r, "unmatched", None) for r in after.rows), layout)
    if exact:
        for r in after.rows:
            if r.salary is not None:
                values[r.row][layout.salary_column] = r.salary_exact

    def holds(row: int, column: str, value: object) -> bool:
        return column in values.get(row, {}) and values[row][column] == value

    if all(holds(e.row, e.column, e.new) for e in edits):
        return True
    if all(holds(e.row, e.column, e.old) for e in edits):
        return False
    return None


async def _read_back(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    snapshot: LeagueSnapshot,
    plan: UpdatePlan,
    written: int,
    sheet: ParsedSheet | None = None,
) -> WriteResult:
    """Read the tab back (or use ``sheet``, already read after the write) and check it."""

    def failed(why: str) -> WriteResult:
        return WriteResult(
            "unknown",
            f"Written ({written} cells), but {why}. Check the tab.",
            "unverified",
            attempted=written,
            applied="yes",
        )

    if sheet is None:
        try:
            sheet = await read_league_sheet(repo, source, clock)
        except LeagueSheetError as e:
            return failed(f"the tab couldn't be read back ({e})")
    after = await prepare_update(repo, snapshot, sheet)
    if after.tab is None or after.plan is None or after.layout is None:
        return failed(f"the tab can't be planned now ({after.problem})")
    values = _cell_values(after.rows, after.layout)
    wrong = [
        f"{e.column}{e.row}"
        for e in plan.edits
        if e.column not in values.get(e.row, {}) or values[e.row][e.column] != e.new
    ]
    if wrong:
        return failed(f"these cells don't hold what was written: {', '.join(wrong[:6])}")
    payroll = after.tab.payroll
    summed = sum(1 for r in after.rows if r.counted and r.salary is not None)
    expected = plan.payroll_after
    if payroll is None or expected is None or abs(payroll - expected) > (summed + 1) / 2:
        return failed(f"PAYROLL reads {_money(payroll)}, not the expected {_money(expected)}")
    if after.plan.changes:
        return failed("the tab still differs from your roster")
    return WriteResult(
        "written",
        f"Written: {written} cells on {after.tab.name}. PAYROLL is now {_money(payroll)}, "
        "as expected.",
        attempted=written,
        applied="yes",
        payroll=payroll,
    )


def _money(amount: int | None) -> str:
    return "unknown" if amount is None else f"${amount:,}"
