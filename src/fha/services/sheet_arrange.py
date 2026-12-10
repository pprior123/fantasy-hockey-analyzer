"""Arranging the owner's tab (plan docs/plans/tab-order.md §0.3): from one fresh
sheet read and the caller's fresh Yahoo roster to ``plan_arrange``.

``prepare_arrange`` runs roster sync's full, unticked plan on that read and hands
the planner exactly its rows, layout and roster, its verdict (``sync=``), the
fresh read's exact salaries and the tab's stored bindings. Arranging is off
(``ARRANGE_ENABLED``) until the owner confirms no formula depends on which row a
player is in (§0.1); every entry point checks the flag, not this function.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from fha.domain.sheet_arrange import ArrangePlan, plan_arrange
from fha.services.aliases import load_aliases
from fha.services.clock import Clock
from fha.services.free_agents import load_free_agent_salaries
from fha.services.league_sheet import load_row_binding_entries, read_league_sheet, tab_reports
from fha.services.sheet_update import SheetUpdate, build_update
from fha.sources.league_sheet.source import LeagueSheetSource
from fha.sources.yahoo.models import LeagueSnapshot
from fha.storage.repository import Repository

ARRANGE_ENABLED = False  # §0.1: True only after the owner's yes, recorded in DECISIONS (TO-6)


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


async def prepare_arrange(
    repo: Repository, clock: Clock, source: LeagueSheetSource, snapshot: LeagueSnapshot
) -> ArrangeUpdate:
    """Read the sheet once and plan the owner's tab's arrangement against ``snapshot``.

    Contract: ``snapshot`` holds a roster the caller fetched fresh from Yahoo, never
    the cached one (the manual confirm: ``page_data(force=True)``; the automatic
    check: the roster it just read). This function fetches no roster itself. New
    automatic matches persist, as on every screen. A failed read
    (``LeagueSheetError``) or storage failure (``RepositoryError``) is raised for the
    caller to word."""
    sheet = await read_league_sheet(repo, source, clock)  # fresh: carries salary_exact
    reports = await tab_reports(repo, sheet, snapshot.teams, await load_aliases(repo))
    free_agents = await load_free_agent_salaries(repo)
    sync = build_update(snapshot, sheet, reports, free_agents.aav)
    tab, layout = sync.tab, sync.layout
    if sync.problem is not None or sync.plan is None or tab is None or layout is None:
        return ArrangeUpdate(sync, None, sync.problem, sync.problem_code)
    report = next(r for r in reports if r.tab is tab)
    plan = plan_arrange(
        sync.rows,
        layout,
        sync.members,
        await load_row_binding_entries(repo, tab.name),  # after this match's own saves
        sync=sync.plan,
        salary_exact={r.row: r.salary_exact for r in tab.rows},
    )
    hows = {m.player_id: m.how for m in report.rows if m.player_id is not None}
    return ArrangeUpdate(sync, plan, hows=hows)
