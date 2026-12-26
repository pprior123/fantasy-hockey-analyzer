"""Admin's league-sheet row review: suggestions, the stale-row hint, the chooser.

Plan ``docs/plans/smarter-match.md`` §0.4-0.6, SPEC §6. Admin only: the page loads
and the sheet writer call ``tab_reports`` and pay nothing for this. Nothing here
binds a row or is stored; the owner confirms a pick through ``/admin/sheet/confirm``.

- ``review_rows`` is the rows up for review: unbound, named, and counted or inside
  the IR block (the writer's rule: an IR row further down may be a contact line).
  The page and the confirm endpoint share it.
- ``listed_rows`` is the unbound rows the page may show: the review rows plus the
  nameless counted or in-block lines (a buyout), shown without controls.
- ``shared_key`` is the rows that read the same as a review row (name and
  position group): binding the key would put them all on one player, so the
  confirm endpoint refuses and the page says so by row numbers.
- ``ReviewRow.stale`` is why a departed player's row can't be confirmed (plan
  stale-row-salary §2.1): its stored entry names someone off the roster or, on the
  owner's tab only, the hint names one (there whatever NHL team the row gives, if nobody
  on that team has the name). The page and the endpoint share it.
- ``unknown_teams`` and ``hidden_note`` keep a row the page doesn't list out of
  the warning and the badge: its cells are never shown (SPEC §4a).
- ``review_tab`` decorates one report: each review row's suggestions (ranked after
  the whole tab's collision check, so sheet order can't decide who is free), the
  hint, and the roster chooser.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from fha.domain.match_suggest import Outside, Suggestion, stale_hint, suggest
from fha.domain.matcher import Aliases, Query
from fha.domain.names import canonical_team
from fha.services.free_agents import candidates
from fha.services.league_sheet import RowMatch, TabReport
from fha.sources.league_sheet.models import SheetRow
from fha.sources.yahoo.models import LeagueSnapshot, Player, Team


@dataclass(frozen=True)
class ReviewRow:
    match: RowMatch
    suggestions: tuple[Suggestion, ...]
    hint: Outside | None
    shared: str | None = None  # why the row can't be confirmed (``shared_key``)
    stale: str | None = None  # why a departed player's row can't be confirmed

    @property
    def hint_team(self) -> str | None:
        """The hinted player's NHL team as the reasons spell it (``TOR``)."""
        return _team(self.hint.candidate.team) if self.hint else None


@dataclass(frozen=True)
class Choice:
    """One roster player in the "Choose from roster" select."""

    player_id: str
    label: str  # "Name · Pos · Team", plus "(on row N)" when matched


@dataclass(frozen=True)
class TabReview:
    reviews: dict[int, ReviewRow]  # by sheet row number
    chooser: tuple[Choice, ...]  # the bound roster, by name


def _shown(row: SheetRow, report: TabReport) -> bool:
    block = report.tab.ir_block
    return row.counted or (block is not None and block[0] <= row.row <= block[1])


def listed_rows(report: TabReport) -> tuple[RowMatch, ...]:
    """The unbound rows Admin lists: counted or in the IR block."""
    return tuple(m for m in report.rows if m.player_id is None and _shown(m.row, report))


def review_rows(report: TabReport) -> tuple[RowMatch, ...]:
    """The rows up for review: listed, with a name, and a cascade result."""
    return tuple(m for m in listed_rows(report) if m.row.name.strip() and m.result is not None)


def shared_key(report: TabReport, key: str) -> str | None:
    """The refusal when more rows than one hold ``key`` (rows by number only)."""
    rows = sorted(m.row.row for m in report.rows if m.key == key)
    if len(rows) < 2:
        return None
    return f"rows {_numbers(rows)} read the same (name and position); change one in the sheet"


def _stale(m: RowMatch, hint: Outside | None, mine: bool) -> str | None:
    """The refusal for a row that is another player's. A hint alone refuses only on the
    owner's tab: elsewhere a manager's wrong name must stay matchable."""
    if mine and (m.left or hint is not None):
        return (
            f"Row {m.row.row} looks like another player's, so matching it would bring the old "
            "salary along. Update my tab drops it and adds the new player"
        )
    if m.left:
        return (
            f"Row {m.row.row} belonged to a player who isn't on this roster now. Only the tab's "
            "manager can fix it, in the sheet"
        )
    return None


def unknown_teams(report: TabReport) -> tuple[str, ...]:
    """The team cells no NHL code matches, from the rows the page may show."""
    return tuple(
        sorted(
            {
                r.team
                for r in report.tab.rows
                if _shown(r, report) and r.team and canonical_team(r.team) is None
            }
        )
    )


def hidden_note(report: TabReport) -> str | None:
    """The badge's text when the tab's only discrepancy is rows the page doesn't list."""
    if report.missing_from_tab or report.payroll_differs or report.cap_differs:
        return None
    if listed_rows(report):
        return None
    hidden = sorted(r.row for r in report.not_on_roster)
    if not hidden:
        return None
    if len(hidden) == 1:
        return f"Row {_numbers(hidden)}, outside the IR block, isn't matched (not shown)"
    return f"Rows {_numbers(hidden)}, outside the IR block, aren't matched (not shown)"


def _numbers(rows: Sequence[int]) -> str:
    """``9``, ``9 and 22``, ``9, 22 and 30``."""
    text = [str(r) for r in rows]
    return text[0] if len(text) == 1 else f"{', '.join(text[:-1])} and {text[-1]}"


def taken_rows(report: TabReport) -> dict[str, list[int]]:
    """Player ID -> the rows matched to him, after the collision check."""
    taken: dict[str, list[int]] = {}
    for m in report.rows:
        if m.player_id is not None:
            taken.setdefault(m.player_id, []).append(m.row.row)
    return taken


def outside(snapshot: LeagueSnapshot, team: Team) -> tuple[Outside, ...]:
    """Every player off ``team``'s roster: other teams' first, then available ones.

    Deduplicated by player ID (the first wins, so roster data beats the available list).
    """
    seen = {e.player.player_id for e in team.roster}
    found: list[Outside] = []

    def add(players: Iterable[Player], owner: str | None) -> None:
        for c in candidates(players):
            if c.player_id not in seen:
                seen.add(c.player_id)
                found.append(Outside(c, owner))

    for other in snapshot.teams:
        if other.team_key != team.team_key:
            add((e.player for e in other.roster), other.name)
    add(snapshot.available, None)
    return tuple(found)


def review_tab(
    report: TabReport, team: Team, snapshot: LeagueSnapshot, aliases: Aliases
) -> TabReview:
    roster = candidates(e.player for e in team.roster)
    taken = taken_rows(report)
    others: tuple[Outside, ...] | None = None  # built on the first review row
    reviews: dict[int, ReviewRow] = {}
    for m in review_rows(report):
        query = Query(m.row.name, m.row.team or None, m.row.position or None)
        found = suggest(query, roster, taken, aliases)
        if others is None:
            others = outside(snapshot, team)
        hint = stale_hint(query, others, found.best_name, aliases, any_team=team.is_mine)
        reviews[m.row.row] = ReviewRow(
            m, found.top, hint, shared_key(report, m.key), _stale(m, hint, team.is_mine)
        )
    chooser = tuple(
        Choice(c.player_id, _label(c.name, c.position, c.team, taken.get(c.player_id, [])))
        for c in sorted(roster, key=lambda c: (c.name, c.player_id))
    )
    return TabReview(reviews, chooser)


def _label(name: str, position: str | None, team: str | None, rows: Sequence[int]) -> str:
    parts = [name, position or "", _team(team) or ""]
    label = " · ".join(p for p in parts if p)
    if rows:
        word = "row" if len(rows) == 1 else "rows"
        label += f" (on {word} {', '.join(map(str, sorted(rows)))})"
    return label


def _team(team: str | None) -> str | None:
    return canonical_team(team) or team or None
