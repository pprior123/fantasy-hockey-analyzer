"""Admin's league-sheet row review (plan smarter-match §0.4-0.6, SPEC §6): synthetic data."""

from dataclasses import replace

from fha.domain.match_suggest import Outside
from fha.domain.matcher import NO_ALIASES, Candidate
from fha.services.free_agents import candidates
from fha.services.league_sheet import TabReport, match_tab
from fha.services.match_review import (
    Choice,
    TabReview,
    listed_rows,
    outside,
    review_rows,
    review_tab,
    taken_rows,
)
from fha.sources.league_sheet.models import ParsedTab, SheetRow
from fha.sources.yahoo.demo import demo_snapshot
from fha.sources.yahoo.models import LeagueSnapshot, Player, RosterEntry, Team

SNAP = demo_snapshot()


def player(pid: str, name: str, nhl: str, pos: str) -> Player:
    return Player(f"g.p.{pid}", pid, name, nhl, pos, tuple(pos.split(",")), "P")


def team(key: str, name: str, *players: Player) -> Team:
    return Team(key, name, False, tuple(RosterEntry(p, "BN") for p in players))


def row(n: int, name: str, pos: str = "C", nhl: str = "TOR", counted: bool = True) -> SheetRow:
    return SheetRow(n, name, pos, nhl, 1_000_000, counted, None if counted else "IR")


def tab(*rows: SheetRow, ir_block: tuple[int, int] | None = None) -> ParsedTab:
    return ParsedTab("Mine", "ok", None, 0, None, "F", rows=rows, ir_block=ir_block)


def snapshot(*teams: Team, available: tuple[Player, ...] = ()) -> LeagueSnapshot:
    return replace(SNAP, teams=teams, available=available)


def reviewed(sheet: ParsedTab, mine: Team, snap: LeagueSnapshot) -> tuple[TabReport, TabReview]:
    report = match_tab(sheet, mine, NO_ALIASES, {})
    return report, review_tab(report, mine, snap, NO_ALIASES)


JOHN = player("1", "John Smith", "TOR", "LW")
JOEL = player("2", "Joel Smith", "TOR", "D")
JAKE = player("3", "Jake Smyth", "BOS", "C")
MIKE = player("4", "Mike Brown", "TOR", "C")
MINE = team("t.1", "Team X", JOHN, JOEL, JAKE, MIKE)


# ---------------------------------------------------------------- suggestions


def test_suggestions_rank_after_the_whole_tabs_collision_check() -> None:
    """The review row comes first in the sheet, yet Joel (row 8) is marked taken; the
    two Mike Brown rows collide, so neither holds him and he isn't marked."""
    sheet = tab(
        row(7, "J. Smith", "LW", "TOR"),
        row(8, "Joel Smith", "D", "TOR"),
        row(9, "Mike Brown"),
        row(10, "Mike Brown"),
    )
    report, review = reviewed(sheet, MINE, snapshot(MINE))
    assert taken_rows(report) == {"2": [8]}
    assert sorted(review.reviews) == [7, 9, 10]
    by_row = {m.row.row: m for m in report.rows}
    for n, rv in review.reviews.items():
        assert rv.match is by_row[n]  # the report's own row: no status or binding changed
    top = review.reviews[7].suggestions
    assert [s.candidate.name for s in top] == ["John Smith", "Jake Smyth", "Joel Smith"]
    assert top[2].reasons == ("pos ✗", "TOR ✓", "name 90", "on row 8")
    for n in (9, 10):
        best = review.reviews[n].suggestions[0]
        assert (best.candidate.name, best.total) == ("Mike Brown", 120.0)
        assert best.reasons == ("C ✓", "TOR ✓", "name 100")


def test_the_chooser_lists_the_whole_roster_by_name_with_taken_rows() -> None:
    _, review = reviewed(tab(row(7, "J. Smith", "LW"), row(8, "Joel Smith", "D")), MINE, SNAP)
    assert review.chooser == (
        Choice("3", "Jake Smyth · C · BOS"),
        Choice("2", "Joel Smith · D · TOR (on row 8)"),
        Choice("1", "John Smith · LW · TOR"),
        Choice("4", "Mike Brown · C · TOR"),
    )


def test_the_chooser_keeps_an_unmapped_team_and_omits_a_blank_one() -> None:
    odd = team(
        "t.1", "Team X", player("5", "Ann Odd", "XYZ", "C"), player("6", "Bea Free", "", "D")
    )
    _, review = reviewed(tab(row(7, "Nobody Here")), odd, SNAP)
    assert [c.label for c in review.chooser] == ["Ann Odd · C · XYZ", "Bea Free · D"]


# ---------------------------------------------------------------- which rows


def test_review_rows_are_named_and_counted_or_in_the_ir_block() -> None:
    buyout = row(8, "  ", "", "")
    in_block = row(12, "Ivan Hurt", counted=False)
    below_block = row(15, "Pat Contact", counted=False)
    sheet = tab(row(7, "J. Smith", "LW"), buyout, in_block, below_block, ir_block=(11, 13))
    report = match_tab(sheet, MINE, NO_ALIASES, {})
    assert [m.row.row for m in listed_rows(report)] == [7, 8, 12]
    assert [m.row.row for m in review_rows(report)] == [7, 12]


def test_an_unbound_or_unrecognized_tab_has_nothing_to_review() -> None:
    sheet = tab(row(7, "J. Smith"))
    assert review_rows(match_tab(sheet, None, NO_ALIASES, {})) == ()
    broken = replace(sheet, status="unrecognized", reason="no PAYROLL")
    assert review_rows(match_tab(broken, MINE, NO_ALIASES, {})) == ()


def test_the_ir_block_bounds_are_inclusive() -> None:
    sheet = tab(
        *(row(n, f"Nobody {n}", counted=False) for n in (10, 11, 13, 14)), ir_block=(11, 13)
    )
    report = match_tab(sheet, MINE, NO_ALIASES, {})
    assert [m.row.row for m in review_rows(report)] == [11, 13]


# ---------------------------------------------------------------- the outside players


BOB = player("10", "Bob Stone", "BOS", "D")


def test_outside_is_other_rosters_then_available_deduplicated_without_the_bound_roster() -> None:
    other = team("t.2", "Team Y", BOB, player("11", "Cal Moved", "TOR", "C"))
    again = replace(BOB, nhl_team="")  # listed twice: the roster's copy wins
    free = player("12", "Dee Free", "", "LW")
    snap = snapshot(MINE, other, available=(JOHN, again, free))
    assert outside(snap, MINE) == (
        Outside(*_candidate(BOB, "Team Y")),
        Outside(*_candidate(other.roster[1].player, "Team Y")),
        Outside(*_candidate(free, None)),
    )


def _candidate(p: Player, owner: str | None) -> tuple[Candidate, str | None]:
    [c] = candidates([p])
    return c, owner


# ---------------------------------------------------------------- the hint


def _hint(sheet_row: SheetRow, mine: Team, snap: LeagueSnapshot) -> Outside | None:
    _, review = reviewed(tab(sheet_row), mine, snap)
    return review.reviews[sheet_row.row].hint


def test_a_row_naming_another_teams_player_gets_the_hint() -> None:
    hint = _hint(row(7, "Bob Stone", "D", "BOS"), MINE, snapshot(MINE, team("t.2", "Team Y", BOB)))
    assert hint is not None
    assert (hint.candidate.name, hint.owner) == ("Bob Stone", "Team Y")


def test_the_hint_shows_the_canonical_team_or_yahoos_string() -> None:
    def hint_team(nhl: str) -> str | None:
        other = team("t.2", "Team Y", replace(BOB, nhl_team=nhl))
        _, review = reviewed(tab(row(7, "Bob Stone", "D", "")), MINE, snapshot(MINE, other))
        return review.reviews[7].hint_team

    assert hint_team("Mon") == "MTL"
    assert hint_team("XYZ") == "XYZ"
    assert hint_team("") is None
    _, review = reviewed(tab(row(7, "Nobody Here")), MINE, SNAP)
    assert review.reviews[7].hint is None
    assert review.reviews[7].hint_team is None


def test_an_available_player_gets_the_hint_with_no_owner() -> None:
    hint = _hint(row(7, "Bob Stone", "D", "BOS"), MINE, snapshot(MINE, available=(BOB,)))
    assert hint is not None
    assert (hint.candidate.player_id, hint.owner) == ("10", None)


def test_a_known_team_mismatch_gives_no_hint() -> None:
    snap = snapshot(MINE, team("t.2", "Team Y", BOB))
    assert _hint(row(7, "Bob Stone", "D", "MTL"), MINE, snap) is None
    assert _hint(row(7, "Bob Stone", "D", ""), MINE, snap) is not None  # unknown: any team


def test_two_outside_hits_give_no_hint() -> None:
    twin = player("13", "Bob Stone", "BOS", "C")
    snap = snapshot(MINE, team("t.2", "Team Y", BOB), available=(twin,))
    assert _hint(row(7, "Bob Stone", "D", "BOS"), MINE, snap) is None


def test_an_outside_player_listed_twice_is_one_hit() -> None:
    snap = snapshot(MINE, team("t.2", "Team Y", BOB), available=(BOB,))
    hint = _hint(row(7, "Bob Stone", "D", "BOS"), MINE, snap)
    assert hint is not None
    assert hint.owner == "Team Y"


def test_a_strong_roster_name_outside_the_top_3_suppresses_the_hint() -> None:
    """Bob Stones (name 95) is taken, at another position and team: he ranks 4th, but
    his name is close enough that the row may be him, so no hint."""
    stones = player("20", "Bob Stones", "TOR", "C")
    decoys = [
        player(str(21 + i), n, "BOS", "D")
        for i, n in enumerate(("Bob Stein", "Rob Stine", "Ron Stone"))
    ]
    mine = team("t.1", "Team X", stones, *decoys)
    sheet = tab(row(7, "Bob Stones", "C", "TOR"), row(8, "Bob Stone", "D", "BOS"))
    snap = snapshot(mine, team("t.2", "Team Y", BOB))
    _, review = reviewed(sheet, mine, snap)
    assert "Bob Stones" not in [s.candidate.name for s in review.reviews[8].suggestions]
    assert review.reviews[8].hint is None
    without = team("t.1", "Team X", *decoys)
    _, review = reviewed(
        tab(row(8, "Bob Stone", "D", "BOS")), without, snapshot(without, team("t.2", "Team Y", BOB))
    )
    assert review.reviews[8].hint is not None  # the gate, not the lookup, hid it
