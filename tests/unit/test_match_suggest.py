"""Match suggestions: the roster ranker and the stale-row hint (plan smarter-match §0.3-0.4)."""

import random
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st
from rapidfuzz import fuzz

from fha.domain.match_suggest import (
    HINT_GATE,
    INITIAL_SURNAME,
    POS_CONTRADICTS,
    POS_GROUP,
    POS_OVERLAP,
    TAKEN,
    TEAM_SAME,
    TOP,
    Outside,
    Suggestion,
    position_codes,
    stale_hint,
    suggest,
)
from fha.domain.matcher import Aliases, Candidate, Query, clear_caches
from fha.domain.names import PositionGroup


@pytest.fixture(autouse=True)
def _fresh_caches() -> None:
    clear_caches()


def cand(pid: str, name: str, team: str | None = None, *eligible: str) -> Candidate:
    return Candidate(pid, name, team, ",".join(eligible) or None, eligible)


JOHN = cand("1", "John Smith", "TOR", "LW")
JAKE = cand("2", "Jake Smyth", "BOS", "C")
JOEL = cand("3", "Joel Smith", "TOR", "D")
WORKED = (JOEL, JAKE, JOHN)


def by_id(found: tuple[Suggestion, ...]) -> dict[str, Suggestion]:
    return {s.candidate.player_id: s for s in found}


# ---------------------------------------------------------------- the worked example


def test_the_worked_example_ranks_john_jake_joel() -> None:
    found = suggest(Query("J. Smith", "TOR", "LW"), WORKED, {"3": (9,)})
    assert [s.candidate for s in found.top] == [JOHN, JAKE, JOEL]
    john, jake, joel = found.top
    assert john.total == pytest.approx(110.0)
    assert john.name_score == pytest.approx(90.0)
    assert john.reasons == ("LW ✓", "TOR ✓", "name 90")
    assert jake.total == pytest.approx(70.6667, abs=1e-3)
    assert jake.name_score == pytest.approx(66.6667, abs=1e-3)
    assert jake.reasons == ("F", "team ≠", "name 67")
    assert joel.total == pytest.approx(70.0)
    assert joel.name_score == pytest.approx(90.0)
    assert joel.reasons == ("pos ✗", "TOR ✓", "name 90", "on row 9")
    assert found.best_name == pytest.approx(90.0)


def test_the_weights_are_the_plans() -> None:
    assert (INITIAL_SURNAME, POS_OVERLAP, POS_GROUP, POS_CONTRADICTS) == (90.0, 10.0, 4.0, -10.0)
    assert (TEAM_SAME, TAKEN, HINT_GATE, TOP) == (10.0, -20.0, 90.0, 3)


# ---------------------------------------------------------------- the name score


@pytest.mark.parametrize(
    "row", ["J. Smith", "Smith, J.", "J Smith", "j smith", "J-Smith", "J_Smith"]
)
def test_an_initial_and_surname_score_90(row: str) -> None:
    [only] = suggest(Query(row), [cand("1", "John Smith")], {}).top
    assert only.name_score == pytest.approx(90.0)
    assert only.total == pytest.approx(90.0)
    assert only.reasons == ("name 90",)


def test_a_surname_typo_within_the_bar_still_counts() -> None:
    # fuzz.ratio("smith", "smithe") = 90.9, at least 85
    [only] = suggest(Query("J. Smithe"), [cand("1", "John Smith")], {}).top
    assert only.name_score == pytest.approx(INITIAL_SURNAME)


def test_a_surname_below_the_bar_gets_no_initial_bonus() -> None:
    # fuzz.ratio("smith", "smyth") = 80, below 85
    [only] = suggest(Query("J. Smith"), [cand("1", "Jake Smyth")], {}).top
    assert only.name_score == pytest.approx(66.6667, abs=1e-3)


def test_a_surname_ratio_of_exactly_85_counts() -> None:
    # 17 shared letters of 20 each: fuzz.ratio = 2 * 17 / 40 = 85.0 exactly
    row, player = "J. " + "a" * 17 + "bbb", "John " + "a" * 17 + "ccc"
    assert fuzz.ratio("a" * 17 + "bbb", "a" * 17 + "ccc") == pytest.approx(85.0)
    [only] = suggest(Query(row), [cand("1", player)], {}).top
    assert only.name_score == pytest.approx(INITIAL_SURNAME)


def test_a_different_initial_gets_no_bonus() -> None:
    [only] = suggest(Query("K. Smith"), [cand("1", "John Smith")], {}).top
    assert only.name_score < INITIAL_SURNAME


def test_a_full_first_name_is_not_an_initial() -> None:
    # "Jo Smith" is two letters: token_sort only (83.33 against the surname)
    [only] = suggest(Query("Jo Smith"), [cand("1", "John Smith")], {}).top
    assert only.name_score < INITIAL_SURNAME


def test_a_lone_initial_is_not_an_initial_and_surname() -> None:
    [only] = suggest(Query("J."), [cand("1", "J Smith")], {}).top
    assert only.name_score < INITIAL_SURNAME


def test_an_initial_with_a_two_word_surname_scores_90() -> None:
    # "de haan" against "j de haan" is only 87.5 by token_sort
    [only] = suggest(Query("J. de Haan"), [cand("1", "Jeff de Haan")], {}).top
    assert only.name_score == pytest.approx(INITIAL_SURNAME)


def test_a_one_word_row_scores_against_the_surname() -> None:
    [only] = suggest(Query("Smith"), [cand("1", "John Smith")], {}).top
    assert only.name_score == pytest.approx(100.0)


def test_a_blank_row_name_scores_zero() -> None:
    [only] = suggest(Query(""), [cand("1", "John Smith")], {}).top
    assert only.name_score == 0.0
    assert only.reasons == ("name 0",)


def test_a_better_fuzzy_score_beats_the_initial_rule() -> None:
    [only] = suggest(Query("John Smith"), [cand("1", "John Smith")], {}).top
    assert only.name_score == pytest.approx(100.0)
    assert only.reasons == ("name 100",)


def test_accents_and_nicknames_score_through_the_matchers_score() -> None:
    found = by_id(
        suggest(
            Query("Tim Stützle"), [cand("1", "Timothy Stutzle"), cand("2", "Tom Stone")], {}
        ).top
    )
    assert found["1"].name_score == pytest.approx(100.0)
    assert found["2"].name_score < 100.0


def test_aliases_apply_to_the_name() -> None:
    aliases = Aliases().with_alias("Nikolai Kovalenko", "Nick Kovalenko Jr")
    [only] = suggest(Query("Nick Kovalenko Jr"), [cand("1", "Nikolai Kovalenko")], {}, aliases).top
    assert only.name_score == pytest.approx(100.0)


def test_best_name_is_over_the_whole_roster_not_the_top_three() -> None:
    # The exact name is pushed out of the top 3 by position, team and being taken.
    exact = cand("9", "Zed Smith", "MTL", "G")
    others = [cand(str(i), "Zed Smit", "TOR", "LW") for i in range(4)]
    found = suggest(Query("Zed Smith", "TOR", "LW"), [exact, *others], {"9": (3,)})
    assert exact not in [s.candidate for s in found.top]
    assert found.best_name == pytest.approx(100.0)


def test_an_empty_roster_suggests_nothing() -> None:
    found = suggest(Query("J. Smith"), [], {})
    assert found.top == ()
    assert found.best_name == 0.0


# ---------------------------------------------------------------- positions


@pytest.mark.parametrize(
    ("cell", "codes", "group"),
    [
        ("C,LW", {"C", "LW"}, PositionGroup.FORWARD),
        ("_LW", {"LW"}, PositionGroup.FORWARD),
        ("L/RW", {"LW", "RW"}, PositionGroup.FORWARD),
        ("LW-RW", {"LW", "RW"}, PositionGroup.FORWARD),
        ("R", {"RW"}, PositionGroup.FORWARD),
        ("Center", {"C"}, PositionGroup.FORWARD),
        ("Left Wing", {"LW"}, PositionGroup.FORWARD),
        ("right wing", {"RW"}, PositionGroup.FORWARD),
        ("Left Winger", {"LW"}, PositionGroup.FORWARD),
        ("Right Winger", {"RW"}, PositionGroup.FORWARD),
        ("left winger/right wing", {"LW", "RW"}, PositionGroup.FORWARD),
        ("Cleft Wing", set(), PositionGroup.FORWARD),
        ("Left Wingback", set(), None),
        ("Defense", {"D"}, PositionGroup.D),
        ("Defence", {"D"}, PositionGroup.D),
        ("Defenseman", {"D"}, PositionGroup.D),
        ("Goalie", {"G"}, PositionGroup.G),
        ("Goaltender", {"G"}, PositionGroup.G),
        ("G", {"G"}, PositionGroup.G),
        ("F", set(), PositionGroup.FORWARD),
        ("W", set(), PositionGroup.FORWARD),
        ("Forward", set(), PositionGroup.FORWARD),
        ("Wing", set(), PositionGroup.FORWARD),
        ("C.LW", {"C", "LW"}, PositionGroup.FORWARD),
        ("LW.RW", {"LW", "RW"}, PositionGroup.FORWARD),
        ("C.D", {"C", "D"}, None),
        ("L.W.", {"LW"}, PositionGroup.FORWARD),
        ("C'LW", {"C", "LW"}, PositionGroup.FORWARD),
        ("LD", {"D"}, PositionGroup.D),
        ("RD", {"D"}, PositionGroup.D),
        ("Winger", set(), PositionGroup.FORWARD),
        ("Goalkeeper", {"G"}, PositionGroup.G),
        ("Défense", {"D"}, PositionGroup.D),
        ("Centre", {"C"}, PositionGroup.FORWARD),
        ("Defenceman", {"D"}, PositionGroup.D),
        ("C/D", {"C", "D"}, None),
        ("F,G", {"G"}, None),
        ("C, Util, BN", {"C"}, PositionGroup.FORWARD),
        ("xyz", set(), None),
        ("", set(), None),
        (None, set(), None),
    ],
    ids=lambda v: repr(v).encode("ascii", "replace").decode(),
)
def test_position_codes(cell: str | None, codes: set[str], group: PositionGroup | None) -> None:
    assert position_codes(cell) == (frozenset(codes), group)


def _one(query: Query, player: Candidate) -> Suggestion:
    [only] = suggest(query, [player], {}).top
    return only


def test_an_overlapping_eligible_position_gives_10_with_its_codes() -> None:
    hit = _one(Query("Ann Lee", position="C,LW"), cand("1", "Ann Lee", None, "LW", "RW"))
    assert hit.total == pytest.approx(100.0 + POS_OVERLAP)
    assert hit.reasons == ("LW ✓", "name 100")


def test_several_overlapping_codes_are_listed_in_order() -> None:
    hit = _one(Query("Ann Lee", position="RW/C"), cand("1", "Ann Lee", None, "C", "RW"))
    assert hit.reasons == ("C/RW ✓", "name 100")


def test_the_same_group_without_a_shared_code_gives_4() -> None:
    hit = _one(Query("Ann Lee", position="C"), cand("1", "Ann Lee", None, "RW"))
    assert hit.total == pytest.approx(100.0 + POS_GROUP)
    assert hit.reasons == ("F", "name 100")


def test_a_group_only_tag_gives_4_against_a_forward() -> None:
    hit = _one(Query("Ann Lee", position="F"), cand("1", "Ann Lee", None, "C"))
    assert hit.total == pytest.approx(100.0 + POS_GROUP)


def test_a_contradicting_group_costs_10() -> None:
    hit = _one(Query("Ann Lee", position="D"), cand("1", "Ann Lee", None, "C"))
    assert hit.total == pytest.approx(100.0 + POS_CONTRADICTS)
    assert hit.reasons == ("pos ✗", "name 100")


@pytest.mark.parametrize("cell", ["C/D", "", None, "xyz"])
def test_a_mixed_blank_or_unknown_cell_gives_no_group_term(cell: str | None) -> None:
    hit = _one(Query("Ann Lee", position=cell), cand("1", "Ann Lee", None, "G"))
    assert hit.total == pytest.approx(100.0)
    assert hit.reasons == ("name 100",)


def test_a_mixed_cell_still_scores_a_shared_code() -> None:
    hit = _one(Query("Ann Lee", position="C/D"), cand("1", "Ann Lee", None, "D"))
    assert hit.total == pytest.approx(100.0 + POS_OVERLAP)
    assert hit.reasons == ("D ✓", "name 100")


def test_a_player_without_positions_gets_no_position_term() -> None:
    hit = _one(Query("Ann Lee", position="D"), Candidate("1", "Ann Lee"))
    assert hit.total == pytest.approx(100.0)


def test_without_eligible_positions_the_display_position_is_used() -> None:
    hit = _one(Query("Ann Lee", position="LW"), Candidate("1", "Ann Lee", None, "C,LW"))
    assert hit.reasons == ("LW ✓", "name 100")


def test_eligible_positions_win_over_the_display_position() -> None:
    hit = _one(Query("Ann Lee", position="LW"), Candidate("1", "Ann Lee", None, "C", ("C", "LW")))
    assert hit.reasons == ("LW ✓", "name 100")


def test_eligible_slots_that_are_not_positions_are_ignored() -> None:
    hit = _one(Query("Ann Lee", position="D"), cand("1", "Ann Lee", None, "C", "Util", "IR+"))
    assert hit.reasons == ("pos ✗", "name 100")


# ---------------------------------------------------------------- team and taken


def test_the_same_canonical_team_gives_10() -> None:
    hit = _one(Query("Ann Lee", "Tampa Bay"), cand("1", "Ann Lee", "TB"))
    assert hit.total == pytest.approx(100.0 + TEAM_SAME)
    assert hit.reasons == ("TBL ✓", "name 100")


def test_a_different_known_team_costs_nothing_but_says_so() -> None:
    hit = _one(Query("Ann Lee", "TOR"), cand("1", "Ann Lee", "BOS"))
    assert hit.total == pytest.approx(100.0)
    assert hit.reasons == ("team ≠", "name 100")


@pytest.mark.parametrize(("row", "player"), [(None, "TOR"), ("TOR", None), ("Nowhere", "TOR")])
def test_an_unknown_team_gives_nothing(row: str | None, player: str | None) -> None:
    hit = _one(Query("Ann Lee", row), cand("1", "Ann Lee", player))
    assert hit.total == pytest.approx(100.0)
    assert hit.reasons == ("name 100",)


def test_a_taken_player_is_still_listed_but_lower() -> None:
    a, b = cand("1", "Ann Lee"), cand("2", "Ann Lee")
    found = suggest(Query("Ann Lee"), [a, b], {"1": (12,)}).top
    assert [s.candidate for s in found] == [b, a]
    assert found[1].total == pytest.approx(100.0 + TAKEN)
    assert found[1].reasons == ("name 100", "on row 12")


def test_a_player_taken_by_several_rows_names_them_and_pays_once() -> None:
    [only] = suggest(Query("Ann Lee"), [cand("1", "Ann Lee")], {"1": (14, 9)}).top
    assert only.total == pytest.approx(100.0 + TAKEN)
    assert only.reasons == ("name 100", "on rows 9, 14")


def test_an_empty_taken_entry_is_not_taken() -> None:
    [only] = suggest(Query("Ann Lee"), [cand("1", "Ann Lee")], {"1": ()}).top
    assert only.total == pytest.approx(100.0)


# ---------------------------------------------------------------- order


def test_the_top_three_only() -> None:
    roster = [cand(str(i), f"Ann Lee{i}") for i in range(5)]
    assert len(suggest(Query("Ann Lee"), roster, {}).top) == TOP


def test_a_tie_on_total_breaks_by_name_score() -> None:
    # A: name 90 + team 10 = 100; B: name 100, no team = 100. B first (name score).
    a = cand("1", "John Smith", "TOR")
    b = cand("2", "J Smith")
    found = suggest(Query("J. Smith", "TOR"), [a, b], {}).top
    assert [s.total for s in found] == pytest.approx([100.0, 100.0])
    assert [s.candidate for s in found] == [b, a]


def test_a_full_tie_breaks_by_name_then_id() -> None:
    roster = [cand("2", "Ann Lee"), cand("1", "Ann Lee"), cand("0", "Ann Leé")]
    found = suggest(Query("Ann Lee"), roster, {}).top
    assert [s.candidate.player_id for s in found] == ["1", "2", "0"]


def _ranking(query: Query, roster: list[Candidate], taken: dict[str, tuple[int, ...]]) -> list[str]:
    """The full ranking, by the plan's key, from the public scores (top=len)."""
    scored = [suggest(query, [p], taken).top[0] for p in roster]
    scored.sort(key=lambda s: (-s.total, -s.name_score, s.candidate.name, s.candidate.player_id))
    return [s.candidate.player_id for s in scored]


NAMES = ["John Smith", "Jake Smyth", "Joel Smith", "Ann Lee", "J Smith", "Bo Stone", "Smith"]
TEAMS = [None, "TOR", "BOS", "Tampa Bay"]
POSITIONS = ["C", "LW", "RW", "D", "G"]


@given(
    st.lists(
        st.tuples(
            st.sampled_from(NAMES),
            st.sampled_from(TEAMS),
            st.lists(st.sampled_from(POSITIONS), max_size=2, unique=True),
            st.booleans(),
        ),
        max_size=8,
    ),
    st.sampled_from(["J. Smith", "Smith, J.", "Ann Lee", "Bo Ston", ""]),
    st.sampled_from(TEAMS),
    st.sampled_from([None, "LW", "D", "F", "C/D"]),
    st.randoms(use_true_random=False),
)
def test_the_result_is_the_top_three_of_the_full_ranking_in_any_order(
    spec: list[tuple[str, str | None, list[str], bool]],
    name: str,
    team: str | None,
    pos: str | None,
    rnd: random.Random,
) -> None:
    roster = [cand(str(i), n, t, *e) for i, (n, t, e, _) in enumerate(spec)]
    taken = {str(i): (i + 2,) for i, (*_, is_taken) in enumerate(spec) if is_taken}
    query = Query(name, team, pos)
    found = suggest(query, roster, taken)
    assert [s.candidate.player_id for s in found.top] == _ranking(query, roster, taken)[:TOP]
    shuffled = roster[:]
    rnd.shuffle(shuffled)
    again = suggest(query, shuffled, taken)
    assert again == found
    assert found.best_name == max((s.name_score for s in _all(query, roster, taken)), default=0.0)


def _all(
    query: Query, roster: list[Candidate], taken: dict[str, tuple[int, ...]]
) -> list[Suggestion]:
    return [suggest(query, [p], taken).top[0] for p in roster]


# ---------------------------------------------------------------- the stale-row hint


def out(pid: str, name: str, team: str | None = None, owner: str | None = "Team X") -> Outside:
    return Outside(cand(pid, name, team), owner)


def test_a_unique_exact_name_elsewhere_is_the_hint() -> None:
    bob = out("7", "Bob Smith", "TOR")
    assert stale_hint(Query("Bob Smith", "TOR"), [bob, out("8", "Al Jones", "TOR")], 50.0) == bob


def test_a_normalized_or_nickname_match_is_the_hint() -> None:
    tim = out("7", "Timothy Stützle", "TB", None)
    assert stale_hint(Query("tim stutzle", "Tampa Bay"), [tim], 0.0) == tim


def test_an_alias_is_applied_before_the_lookup() -> None:
    aliases = Aliases().with_alias("Nikolai Kovalenko", "Nick Kovalenko Jr")
    nik = out("7", "Nikolai Kovalenko", "UTA")
    assert stale_hint(Query("Nick Kovalenko Jr"), [nik], 0.0, aliases) == nik


def test_a_fuzzy_name_is_never_a_hint() -> None:
    assert stale_hint(Query("Bob Smyth", "TOR"), [out("7", "Bob Smith", "TOR")], 0.0) is None


def test_two_hits_give_no_hint() -> None:
    hits = [out("7", "Bob Smith", "TOR", "Team X"), out("8", "Bob Smith", "TOR", None)]
    assert stale_hint(Query("Bob Smith", "TOR"), hits, 0.0) is None


def test_one_player_listed_twice_is_one_hit() -> None:
    bob = out("7", "Bob Smith", "TOR")
    assert stale_hint(Query("Bob Smith"), [bob, out("7", "Bob Smith", "TOR", None)], 0.0) == bob


def test_a_known_team_mismatch_gives_no_hint() -> None:
    assert stale_hint(Query("Bob Smith", "TOR"), [out("7", "Bob Smith", "BOS")], 0.0) is None


def test_a_known_team_rejects_a_player_without_one() -> None:
    assert stale_hint(Query("Bob Smith", "TOR"), [out("7", "Bob Smith", None)], 0.0) is None


def test_a_known_team_picks_the_one_on_that_team() -> None:
    tor = out("8", "Bob Smith", "TOR")
    hits = [out("7", "Bob Smith", "BOS"), tor]
    assert stale_hint(Query("Bob Smith", "Toronto"), hits, 0.0) == tor


@pytest.mark.parametrize("team", [None, "", "Nowhere"])
def test_a_blank_or_unknown_row_team_counts_every_name_hit(team: str | None) -> None:
    bob = out("7", "Bob Smith", "BOS")
    assert stale_hint(Query("Bob Smith", team), [bob], 0.0) == bob


@pytest.mark.parametrize("nhl", ["BOS", None], ids=["another team", "no team"])
def test_any_team_lets_a_name_nobody_on_the_rows_team_has_be_the_hint(nhl: str | None) -> None:
    bob = out("7", "Bob Smith", nhl)
    others = [out("8", "Al Jones", "TOR"), bob, replace(bob, owner=None)]  # listed twice: one hit
    assert stale_hint(Query("Bob Smith", "TOR"), others, 0.0, any_team=True) == bob
    assert stale_hint(Query("Bob Smith", "TOR"), others, 0.0) is None


def test_any_team_still_prefers_the_one_on_the_rows_team() -> None:
    tor = out("8", "Bob Smith", "TOR")
    hits = [out("7", "Bob Smith", "BOS"), tor, out("9", "Bob Smith", "NYR")]
    assert stale_hint(Query("Bob Smith", "TOR"), hits, 0.0, any_team=True) == tor


@pytest.mark.parametrize(
    "teams", [("BOS", "NYR"), ("TOR", "TOR"), ("TOR", "TOR", "BOS")], ids="-".join
)
def test_any_team_gives_no_hint_when_several_fit_equally(teams: tuple[str, ...]) -> None:
    hits = [out(str(i), "Bob Smith", nhl) for i, nhl in enumerate(teams)]
    assert stale_hint(Query("Bob Smith", "TOR"), hits, 0.0, any_team=True) is None


def test_any_team_keeps_the_gate_and_the_exact_name() -> None:
    bob = out("7", "Bob Smith", "BOS")
    assert stale_hint(Query("Bob Smith", "TOR"), [bob], HINT_GATE, any_team=True) is None
    assert stale_hint(Query("Bob Smyth", "TOR"), [bob], 0.0, any_team=True) is None


def test_the_gate_hides_the_hint_at_a_roster_name_of_90() -> None:
    bob = out("7", "Bob Smith", "TOR")
    assert stale_hint(Query("Bob Smith"), [bob], 89.99) == bob
    assert stale_hint(Query("Bob Smith"), [bob], HINT_GATE) is None
    assert stale_hint(Query("Bob Smith"), [bob], 100.0) is None


def test_a_blank_name_gives_no_hint() -> None:
    assert stale_hint(Query(""), [out("7", "", None)], 0.0) is None


def test_no_others_give_no_hint() -> None:
    assert stale_hint(Query("Bob Smith"), [], 0.0) is None
