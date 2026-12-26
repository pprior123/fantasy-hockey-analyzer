"""Admin's league-sheet row review (plan smarter-match §0.4-0.6, SPEC §6): synthetic data."""

from dataclasses import replace

from fha.domain.match_suggest import Outside
from fha.domain.matcher import NO_ALIASES, Candidate
from fha.services.free_agents import candidates
from fha.services.league_sheet import TabReport, match_tab
from fha.services.match_review import (
    Choice,
    TabReview,
    hidden_note,
    listed_rows,
    outside,
    review_rows,
    review_tab,
    shared_key,
    taken_rows,
    unknown_teams,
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


# ---------------------------------------------------------------- a shared key (SM-R1 F3)


def test_a_key_two_rows_share_is_refused_by_row_number() -> None:
    """A counted row and a hidden one (or two review rows) read the same: binding the key
    would put both on one player. The refusal names rows only, no cell content."""
    sheet = tab(
        row(7, "Zed Nobody"),
        row(9, "Ann Other", "D"),
        row(10, "Ann Other", "D"),
        row(12, "Ann Other", "D", counted=False),
        row(22, "Zed Nobody", counted=False),
        ir_block=(11, 13),
    )
    report, review = reviewed(sheet, MINE, SNAP)
    zed = "rows 7 and 22 read the same (name and position); change one in the sheet"
    ann = "rows 9, 10 and 12 read the same (name and position); change one in the sheet"
    assert shared_key(report, "zed nobody|F") == zed
    assert shared_key(report, "ann other|D") == ann
    assert {n: rv.shared for n, rv in review.reviews.items()} == {7: zed, 9: ann, 10: ann, 12: ann}


def test_a_key_one_row_holds_is_not_shared() -> None:
    report, review = reviewed(tab(row(7, "Zed Nobody"), row(8, "Zed Nobody", "D")), MINE, SNAP)
    assert shared_key(report, "zed nobody|F") is None
    assert shared_key(report, "nobody|F") is None
    assert [rv.shared for rv in review.reviews.values()] == [None, None]


# ---------------------------------------------------------------- unknown teams and the badge


def test_unknown_teams_leave_out_rows_the_page_doesnt_list() -> None:
    sheet = tab(
        row(7, "A", nhl="Zeta"),
        row(8, "B", nhl="Alpha"),
        row(9, "C", nhl="TOR"),
        row(10, "", nhl=""),
        row(12, "D", nhl="Inblock", counted=False),
        row(15, "E", nhl="Hidden", counted=False),
        ir_block=(11, 13),
    )
    report = match_tab(sheet, MINE, NO_ALIASES, {})
    assert "Hidden" in report.unknown_teams  # the shared report is unchanged
    assert unknown_teams(report) == ("Alpha", "Inblock", "Zeta")


def matched(*extra: SheetRow, payroll: int | None = None, cap: int | None = None) -> TabReport:
    """MINE's four players, all matched, plus ``extra``."""
    rows = [row(n, p.name, p.display_position, "TOR") for n, p in enumerate(MINE_PLAYERS, 7)]
    sheet = replace(tab(*rows, *extra, ir_block=(12, 13)), payroll=payroll, cap=cap)
    return match_tab(sheet, MINE, NO_ALIASES, {}, sheet_cap=cap)


MINE_PLAYERS = (JOHN, JOEL, JAKE, MIKE)


def test_a_hidden_row_alone_is_the_badge_by_row_number() -> None:
    report = matched(row(31, "Pat Contact", counted=False))
    assert report.has_discrepancies  # the shared aggregate is unchanged
    assert hidden_note(report) == "Row 31, outside the IR block, isn't matched (not shown)"
    two = matched(row(31, "Pat Contact", counted=False), row(33, "Lee Phone", counted=False))
    assert hidden_note(two) == "Rows 31 and 33, outside the IR block, aren't matched (not shown)"


def test_the_badge_note_is_none_with_a_visible_discrepancy_or_none_at_all() -> None:
    hidden = row(31, "Pat Contact", counted=False)
    assert not matched().has_discrepancies
    assert hidden_note(matched()) is None
    assert hidden_note(matched(hidden, row(12, "Ivan Hurt", counted=False))) is None
    assert hidden_note(matched(hidden, row(20, "Zed Nobody"))) is None
    assert hidden_note(matched(hidden, payroll=1)) is None  # payroll differs
    capped = replace(matched(hidden, cap=1), sheet_cap=2)
    assert capped.cap_differs
    assert hidden_note(capped) is None
    unrecognized = replace(tab(hidden), status="unrecognized", reason="no PAYROLL")
    idle = match_tab(unrecognized, MINE, NO_ALIASES, {})
    assert not idle.has_discrepancies  # every row unbound, none reported
    assert hidden_note(idle) is None
    short = match_tab(tab(row(7, "John Smith", "LW"), hidden), MINE, NO_ALIASES, {})
    assert short.missing_from_tab
    assert hidden_note(short) is None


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


# ---------------------------------------------------------------- a departed player's row

BOBS_TEAM = team("t.2", "Team Y", BOB)
GONE = {"nobody here|F": {"player_id": "99", "how": "confirmed"}}


def _stale_of(sheet_row: SheetRow, mine: bool, entries: dict[str, dict[str, str]]) -> str | None:
    owner = replace(MINE, is_mine=mine)
    report = match_tab(tab(sheet_row), owner, NO_ALIASES, entries)
    review = review_tab(report, owner, snapshot(owner, BOBS_TEAM), NO_ALIASES)
    return review.reviews[sheet_row.row].stale


OWNERS = (
    "Row 7 looks like another player's, so matching it would bring the old salary along. "
    "Update my tab drops it and adds the new player"
)


def test_a_left_row_is_stale_on_every_tab_in_that_tabs_words() -> None:
    left = row(7, "Nobody Here")
    assert _stale_of(left, True, GONE) == OWNERS
    assert _stale_of(left, False, GONE) == (
        "Row 7 belonged to a player who isn't on this roster now. Only the tab's manager can "
        "fix it, in the sheet"
    )
    assert _stale_of(left, True, {}) is None
    assert _stale_of(left, False, {}) is None


def test_the_hint_alone_blocks_a_match_only_on_the_owners_tab() -> None:
    hinted = row(7, "Bob Stone", "D", "BOS")
    assert _stale_of(hinted, True, {}) == OWNERS
    assert _stale_of(hinted, False, {}) is None


def test_an_outdated_nhl_team_hides_the_hint_only_on_another_tab() -> None:
    traded = row(7, "Bob Stone", "D", "MTL")  # Bob plays for BOS now
    assert _stale_of(traded, True, {}) == OWNERS
    assert _stale_of(traded, False, {}) is None


def test_a_disputed_row_is_stale_though_a_roster_name_fits() -> None:
    entries = {"john smith|F": {"player_id": "99", "how": "written"}}
    assert _stale_of(row(7, "John Smith", "LW"), True, entries) == OWNERS
