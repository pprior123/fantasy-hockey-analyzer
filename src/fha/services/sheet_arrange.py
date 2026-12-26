"""Arranging the owner's tab (plan docs/plans/tab-order.md §0.3): from one fresh
sheet read and the caller's fresh Yahoo roster to ``plan_arrange``.

``prepare_arrange`` reads the bindings document once (one snapshot, §0.9) and
matches against it without persisting anything. It runs roster sync's full,
unticked plan on that read and hands the planner exactly its rows, layout and
roster, its verdict (``sync=``), the fresh read's exact salaries and the
snapshot's row bindings: the rebinds' expectations are that same snapshot. Arranging is on
(``ARRANGE_ENABLED``) because the owner confirmed no formula depends on which row a
player is in (§0.1); every entry point checks the flag, not this module.

``write_arrange`` writes that plan in one batch under an ``arrange`` attempt,
then reads the tab back (exact salaries; a re-plan with the rebinds applied in
memory, by a match that persists nothing) and only then moves the rebinds'
bindings, all or none, by a compare-and-set that also checks every final key
(§0.6, §0.9). That update always runs, even with no rebinds. The last check before
sending asks the same of the entries as they are then: if the rebinds would conflict,
nothing is sent (plan stale-row-salary §2.1).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from fha.domain.names import row_key
from fha.domain.sheet_arrange import ArrangePlan, Binding, Rebind, plan_arrange
from fha.domain.sheet_update import TabLayout, in_ir_block
from fha.services.aliases import load_aliases
from fha.services.clock import Clock
from fha.services.free_agents import load_free_agent_salaries
from fha.services.league_sheet import (
    BindingsChange,
    TabReport,
    load_bindings,
    match_reports,
    move_row_bindings,
    read_league_sheet,
    rebinds_hold,
    unsaved_tab_reports,
)
from fha.services.sheet_update import (
    AttemptSource,
    SheetUpdate,
    WriteJournal,
    WriteResult,
    _cleared,
    _landed,
    _money,
    _storage_failed,
    _write_and_verify,
    build_update,
    journaled_write,
    read_generation,
)
from fha.sources.league_sheet.models import LeagueSheetError, ParsedSheet, ParsedTab
from fha.sources.league_sheet.source import LeagueSheetSource
from fha.sources.league_sheet.writer import BeforePost, LeagueSheetWriter
from fha.sources.yahoo.models import LeagueSnapshot
from fha.storage.repository import Repository, RepositoryError

log = logging.getLogger(__name__)

# On (TO-6): the owner confirmed that no formula depends on which row a player is
# in, only PAYROLL's total over the whole range (§0.1, §3; DECISIONS 2026-12-10
# "Arranging the owner's tab: no formula depends on a player's row"). Setting it
# False turns every arrange path off; withdrawing consent always works.
ARRANGE_ENABLED = True


@dataclass(frozen=True)
class ArrangeUpdate:
    """The arrange plan for the owner's tab, or the problem that stops any plan."""

    sync: SheetUpdate  # roster sync's unticked plan on the same read
    plan: ArrangePlan | None  # None when ``problem`` is set
    problem: str | None = None
    problem_code: str | None = None
    # How each matched player's row was bound in this match (player ID -> RowMatch.how):
    # a rebind with no stored ``how`` stores this one (plan §5, TO-3b note).
    hows: Mapping[str, str | None] = field(default_factory=dict)
    # The tab's row bindings the plan was made with (row key -> binding), from the one
    # snapshot: what each rebind's source and each final key must still hold when the
    # rebinds are persisted (§0.6, §0.9).
    bindings: Mapping[str, Binding] = field(default_factory=dict)
    # Each matched player's final row key -> the planned player (§0.9, F2).
    finals: Mapping[str, str] = field(default_factory=dict)
    sheet: ParsedSheet | None = None  # the read planned from; None when ``problem`` is set
    gen: int = 0  # the write generation read just before that read (G0, plan §0.9)
    # The bindings document's consent_rev in the one snapshot: the automatic
    # arrange sends only while it is unchanged; a manual consent save checks the
    # preview's revision instead (TO-R4 finding 1, TO-R5 findings 1 and 2).
    consent_rev: int = 0


async def prepare_arrange(
    repo: Repository, clock: Clock, source: LeagueSheetSource, snapshot: LeagueSnapshot
) -> ArrangeUpdate:
    """Read the sheet once and plan the owner's tab's arrangement against ``snapshot``.

    Contract: ``snapshot`` holds a roster the caller fetched fresh from Yahoo, never
    the cached one (the manual confirm: ``page_data(force=True)``; the automatic
    check: the roster it just read). This function fetches no roster itself. The
    bindings document is read once, after the sheet, and that snapshot is used for
    the sync verdict's matching, the planner and the rebinds' expectations (plan
    tab-order §0.9, F2); this match persists nothing. A failed read
    (``LeagueSheetError``) or storage failure (``RepositoryError``) is raised for the
    caller to word."""
    gen = await read_generation(repo)  # G0: just before the read the plan comes from
    sheet = await read_league_sheet(repo, source, clock)  # fresh: carries salary_exact
    aliases = await load_aliases(repo)
    bound = await load_bindings(repo)  # the one snapshot
    reports = match_reports(
        sheet, snapshot.teams, aliases, bound.tabs, bound.rows, tab_revs=bound.tab_rev
    )
    sync = await _sync(repo, snapshot, sheet, reports)
    bindings = {} if sync.tab is None else bound.entries(sync.tab.name)
    return replace(
        _arranged(sheet, sync, reports, bindings), gen=gen, consent_rev=bound.consent_rev
    )


async def _sync(
    repo: Repository, snapshot: LeagueSnapshot, sheet: ParsedSheet, reports: Sequence[TabReport]
) -> SheetUpdate:
    free_agents = await load_free_agent_salaries(repo)
    return build_update(snapshot, sheet, reports, free_agents.aav)


def _arranged(
    sheet: ParsedSheet,
    sync: SheetUpdate,
    reports: Sequence[TabReport],
    bindings: Mapping[str, Binding],
) -> ArrangeUpdate:
    tab, layout = sync.tab, sync.layout
    if sync.problem is not None or sync.plan is None or tab is None or layout is None:
        return ArrangeUpdate(sync, None, sync.problem, sync.problem_code)
    report = next(r for r in reports if r.tab is tab)
    plan = plan_arrange(
        sync.rows,
        layout,
        sync.members,
        bindings,
        sync=sync.plan,
        salary_exact={r.row: r.salary_exact for r in tab.rows},
    )
    hows = {m.player_id: m.how for m in report.rows if m.player_id is not None}
    members = {m.player_id for m in sync.members}
    moved = {r.player_id: r.new_key for r in plan.rebinds}
    finals = {
        moved.get(r.player_id, row_key(r.name, r.position)): r.player_id
        for r in sync.rows
        if r.name and r.player_id in members and (r.counted or in_ir_block(r.row, layout))
    }  # the rows the planner placed: a matched player's rebind key, else his own
    return ArrangeUpdate(sync, plan, hows=hows, bindings=bindings, finals=finals, sheet=sheet)


# ---------------------------------------------------------------- the write

BeforeArrange = Callable[[ArrangeUpdate], Awaitable[str | None]]
# The read-back's sheet in; a code if the rebinds must not be persisted (consent's
# identities no longer hold, §0.6), or None.
BeforeRebind = Callable[[ParsedSheet], Awaitable[str | None]]


async def write_arrange(
    repo: Repository,
    clock: Clock,
    source: LeagueSheetSource,
    writer: LeagueSheetWriter,
    snapshot: LeagueSnapshot,
    *,
    by: AttemptSource,
    before_write: BeforeArrange | None = None,
    before_rebind: BeforeRebind | None = None,
    before_post: BeforePost | None = None,
    deadline: float | None = None,
    also: BindingsChange | None = None,
) -> WriteResult:
    """Plan the arrangement from one fresh read and write it in one batch, under an
    ``arrange`` attempt record (plan tab-order §0.6), then read the tab back and
    persist the rebinds.

    ``snapshot``: a roster fetched fresh (``prepare_arrange``'s contract).
    ``before_write`` is the caller's last word on the plan (the preview's digest,
    consent): a code refuses. ``before_rebind`` gets the verified read-back and
    is the last word before the rebinds are persisted: a code leaves them unsaved
    and is the result's code (written, the cells verified). ``also`` changes the
    bindings document in the rebinds' own update (consent), so it lands only on a
    full success. ``before_post`` stays the last read before the send: the check of the
    rows' entries runs just before it. The entry points check ``ARRANGE_ENABLED``; this function
    doesn't."""
    try:
        update = await prepare_arrange(repo, clock, source, snapshot)
    except LeagueSheetError as e:
        return WriteResult(
            "unreadable",
            f"Nothing was written: the sheet couldn't be read ({e}).",
            "sheet_unreadable",
        )
    except RepositoryError:
        return _storage_failed()
    plan, tab, layout, sheet = update.plan, update.sync.tab, update.sync.layout, update.sheet
    if update.problem is not None or plan is None or tab is None or layout is None or not sheet:
        return WriteResult("refused", f"Nothing was written: {update.problem}", update.problem_code)
    if not plan.ok:
        refusal = plan.refusals[0]
        return WriteResult("refused", f"Nothing was written: {refusal}", "refusal", refusal=refusal)
    if not plan.edits:
        return WriteResult("up_to_date", f"Nothing to write: {tab.name} is already in order.")
    if before_write is not None:
        try:
            code = await before_write(update)
        except RepositoryError:
            return _storage_failed()
        if code is not None:
            return WriteResult("refused", "Nothing was written: the check refused.", code)
    refused = _cleared(sheet, tab, plan.edits, update.sync.rows, layout)
    if refused is not None:
        return refused
    written = len(plan.edits)

    async def settle(after: ParsedSheet | None) -> WriteResult:
        log.info(
            "sheet arrange written to %s: %s",
            tab.name,
            "; ".join(f"{c.action} {c.name}" for c in plan.changes),
        )
        if after is None:
            try:
                after = await read_league_sheet(repo, source, clock)
            except LeagueSheetError as e:
                return _unverified(written, f"the tab couldn't be read back ({e})")
        why = await _arranged_wrong(repo, snapshot, update, plan, tab, layout, after)
        if why is not None:
            return _unverified(written, why)
        changes = tuple(f"{c.action} {c.name}" for c in plan.changes)
        moved = sum(c.from_row != c.to_row for c in plan.changes)

        def unsaved(code: str, why: str) -> WriteResult:
            return WriteResult(
                "written",
                f"Written: {written} cells on {tab.name}, but the ordering isn't verified: "
                f"{why}. Open Tidy my tab again.",
                code,
                attempted=written,
                applied="yes",
                payroll=tab.payroll,
                changes=changes,
                moved=moved,
            )

        if before_rebind is not None and (code := await before_rebind(after)) is not None:
            log.warning("sheet arrange: rebinds not persisted (%s)", code)
            return unsaved(code, "the tab or its binding changed during the write")
        conflicts = await move_row_bindings(
            repo,
            tab.name,
            plan.rebinds,
            update.bindings,
            update.hows,
            update.sync.binding,
            finals=update.finals,
            also=also,
        )
        if conflicts:
            log.warning("sheet arrange: rebinds not persisted, %d key(s) changed", len(conflicts))
            return unsaved(
                "ordering_unverified",
                "a row's binding changed during the write, and that change stands",
            )
        return WriteResult(
            "written",
            f"Written: {written} cells on {tab.name}. It is in order, and PAYROLL is still "
            f"{_money(tab.payroll)}.",
            attempted=written,
            applied="yes",
            payroll=tab.payroll,
            changes=changes,
            moved=moved,
        )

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
            exact=True,
        )

    async def last_check() -> str | None:
        # An entry changed since the plan (a dispute, a confirm of another player): the
        # rebinds would conflict after the write, so don't send it.
        try:
            held = await rebinds_hold(
                repo,
                tab.name,
                plan.rebinds,
                update.bindings,
                update.hows,
                update.sync.binding,
                update.finals,
            )
        except RepositoryError:
            return "storage_failed"
        if not held:
            return "tab_changed"
        return None if before_post is None else await before_post()

    journal = WriteJournal(repo, by, "arrange")
    return await journaled_write(journal, clock, written, last_check, send, gen0=update.gen)


def _unverified(written: int, why: str) -> WriteResult:
    return WriteResult(
        "unknown",
        f"Written ({written} cells), but {why}. Check the tab.",
        "unverified",
        attempted=written,
        applied="yes",
    )


async def _arranged_wrong(
    repo: Repository,
    snapshot: LeagueSnapshot,
    update: ArrangeUpdate,
    plan: ArrangePlan,
    tab: ParsedTab,
    layout: TabLayout,
    sheet: ParsedSheet,
) -> str | None:
    """The read-back (plan tab-order §0.6): why ``sheet``, read after the write, isn't
    the arrangement written, or None. Every edited cell holds its new value, each
    written salary exactly (the fresh ``salary_exact``, never the rounded value);
    PAYROLL is unchanged; and re-planning with the rebinds applied in memory, by a
    matching pass that persists nothing, gives no edits, rebinds or refusals."""
    if _landed(sheet, tab, plan.edits) is not True:
        return "the tab doesn't hold the cells that were written"
    after = next(t for t in sheet.tabs if t.name == tab.name)  # _landed found it
    exact = {r.row: r.salary_exact for r in after.rows}
    inexact = [
        f"{e.column}{e.row}"
        for e in plan.edits
        if e.column == layout.salary_column and e.new is not None and exact.get(e.row) != e.new
    ]
    if inexact:
        return f"these salaries don't hold exactly what was written: {', '.join(inexact[:6])}"
    if after.payroll != tab.payroll:
        return f"PAYROLL reads {_money(after.payroll)}, not the unchanged {_money(tab.payroll)}"
    bindings = _rebound(update.bindings, plan.rebinds, update.hows)
    reports = await unsaved_tab_reports(
        repo, sheet, snapshot.teams, await load_aliases(repo), tab=tab.name, rows=bindings
    )
    again = _arranged(sheet, await _sync(repo, snapshot, sheet, reports), reports, bindings)
    if again.plan is None:
        return f"the tab can't be planned now ({again.problem})"
    if again.plan.refusals:
        return f"it can't be checked now ({again.plan.refusals[0]})"
    if again.plan.edits or again.plan.rebinds:
        return "the tab still isn't in order"
    return None


def _rebound(
    bindings: Mapping[str, Binding], rebinds: Sequence[Rebind], hows: Mapping[str, str | None]
) -> dict[str, Binding]:
    """``bindings`` with each rebind's binding moved to its new key (in memory)."""
    moved = dict(bindings)
    for r in rebinds:
        if (old := moved.get(r.old_key)) is not None and old.player_id == r.player_id:
            del moved[r.old_key]
    for r in rebinds:
        moved[r.new_key] = Binding(r.player_id, r.how or hows.get(r.player_id))
    return moved
