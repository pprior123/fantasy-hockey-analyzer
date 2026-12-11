"""Name normalization, nicknames, NHL team codes and position groups (SPEC §6)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fha.domain.names import (
    NHL_TEAMS,
    PositionGroup,
    canonical_team,
    name_keys,
    name_matcher,
    name_matches,
    normalize_name,
    position_group,
    row_key,
    surname,
    team_spellings,
)

# ---------------------------------------------------------------- normalize_name


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("Connor McDavid", "connor mcdavid"),
        ("  Connor   McDavid ", "connor mcdavid"),
        ("Tim Stützle", "tim stutzle"),
        ("Nils Åman", "nils aman"),
        ("Alexis Lafrenière", "alexis lafreniere"),
        ("Mikael Pyyhtiä", "mikael pyyhtia"),
        ("Frederik Andersen", "frederik andersen"),
        ("Jonas Røndbjerg", "jonas rondbjerg"),
        ("Oliver Ekman-Larsson", "oliver ekman larsson"),
        ("Hardy Haman Aktell", "hardy haman aktell"),
        ("J.T. Compher", "jt compher"),
        ("J.T Compher", "jt compher"),
        ("Ryan O'Reilly", "ryan oreilly"),
        ("Ryan O\N{RIGHT SINGLE QUOTATION MARK}Reilly", "ryan oreilly"),
        ("Ryan O\N{MODIFIER LETTER APOSTROPHE}Reilly", "ryan oreilly"),
        ("McDavid, Connor", "connor mcdavid"),
        ("Carlsson,\N{NO-BREAK SPACE}Leo", "leo carlsson"),
        ("Di Giuseppe, Phillip", "phillip di giuseppe"),
        ("Smith, John, Jr.", "john jr smith"),  # the first comma splits, as in surname()
        ("Leo\N{NO-BREAK SPACE}Carlsson", "leo carlsson"),
        ("Andersen", "andersen"),
        ("Andersen,", "andersen"),
        ("", ""),
        ("  ", ""),
    ],
)
def test_normalize_name(raw: str, normalized: str) -> None:
    assert normalize_name(raw) == normalized


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("\N{LATIN CAPITAL LETTER AE WITH MACRON}", "ae"),  # needs two folds: Ǣ -> ǣ -> æ -> ae
        ("\N{GREEK UPSILON WITH HOOK SYMBOL}", "\N{GREEK SMALL LETTER UPSILON}"),
    ],
)
def test_letters_that_need_two_folds_settle(raw: str, normalized: str) -> None:
    assert normalize_name(raw) == normalized


@given(st.text())
def test_normalize_name_is_idempotent(raw: str) -> None:
    once = normalize_name(raw)
    assert normalize_name(once) == once


NAME_PART = st.text(alphabet=st.characters(categories=["L"]), min_size=1, max_size=12)


@given(NAME_PART, NAME_PART)
def test_last_first_and_first_last_normalize_alike(first: str, last: str) -> None:
    assert normalize_name(f"{last}, {first}") == normalize_name(f"{first} {last}")


@given(st.text())
def test_normalized_names_are_plain_casefolded_words(raw: str) -> None:
    normalized = normalize_name(raw)
    assert normalized == " ".join(normalized.split())
    assert all(ch.isalnum() or ch == " " for ch in normalized)
    # Casefolded, not lowercased: casefold() maps lowercase Cherokee to uppercase.
    assert normalized == normalized.casefold()
    assert normalize_name(normalized) == normalized
    if raw.isascii():
        assert normalize_name(raw.upper()) == normalize_name(raw.lower()) == normalized


def test_cherokee_casefolds_to_uppercase() -> None:
    assert normalize_name("\uab70") == normalize_name("\u13a0") == "\u13a0"


# ---------------------------------------------------------------- name_keys (nicknames)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Matt Boldy", "Matthew Boldy"),
        ("Matty Beniers", "Matthew Beniers"),
        ("Matt Dumba", "Mathew Dumba"),
        ("Mitch Marner", "Mitchell Marner"),
        ("Alex Kerfoot", "Alexander Kerfoot"),
        ("Alexandre Carrier", "Alex Carrier"),
        ("Mike Matheson", "Michael Matheson"),
        ("Mikey Anderson", "Michael Anderson"),
        ("Will Borgen", "William Borgen"),
        ("Cam York", "Cameron York"),
        ("Cal Foote", "Callan Foote"),
        ("Josh Mahura", "Joshua Mahura"),
        ("Tim Stutzle", "Timothy Stützle"),
        ("Nick Paul", "Nicholas Paul"),
        ("Nicolas Petan", "Nic Petan"),
        ("Nick Perbix", "Nicklaus Perbix"),
        ("Zac Jones", "Zachary Jones"),
        ("Zach Werenski", "Zachary Werenski"),
        ("Johnny Gruden", "Jonathan Gruden"),
        ("Johnny Kovacevic", "Johnathan Kovacevic"),
        ("Jake Christiansen", "Jacob Christiansen"),
        ("Tom Wilson", "Thomas Wilson"),
        ("Teddy Blueger", "Theodor Blueger"),
        ("Charlie Mcavoy", "Charles McAvoy"),
        ("Joey Anderson", "Joseph Anderson"),
        ("Gabriel Vilardi", "Gabe Vilardi"),
        ("Tony Deangelo", "Anthony DeAngelo"),
        ("Phil Di Giuseppe", "Phillip Di Giuseppe"),
        ("Egor Zamula", "Yegor Zamula"),
        ("Vasily Ponomarev", "Vasiliy Ponomarev"),
        ("Louis Belpedio", "Louie Belpedio"),
        ("Nikolai Knyzhov", "Nicolai Knyzhov"),
        ("Max Willman", "Maxwell Willman"),
        ("Dmitri Voronkov", "Dimitri Voronkov"),
        ("Boldy, Matt", "Matthew Boldy"),
    ],
)
def test_nicknames_share_a_key(a: str, b: str) -> None:
    assert name_keys(a) & name_keys(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Matt Boldy", "Mitchell Boldy"),
        ("Alex Kerfoot", "Andrew Kerfoot"),
        ("Jack Hughes", "Quinn Hughes"),
        ("Cal Foote", "Nolan Foote"),
        ("Elias Pettersson", "Marcus Pettersson"),
    ],
)
def test_different_first_names_do_not_share_a_key(a: str, b: str) -> None:
    assert not name_keys(a) & name_keys(b)


def test_a_first_name_in_two_groups_has_both_keys() -> None:
    # Cal is short for Callan (Foote) and for Calvin (Clutterbuck).
    assert name_keys("Cal Foote") == {"callan foote", "calvin foote"}
    assert name_keys("Calvin Clutterbuck") & name_keys("Cal Clutterbuck")


def test_a_name_without_a_nickname_is_its_own_key() -> None:
    assert name_keys("Connor McDavid") == {"connor mcdavid"}
    assert name_keys("Andersen") == {"andersen"}
    assert name_keys("") == set()


# ---------------------------------------------------------------- surname


@pytest.mark.parametrize(
    ("raw", "last"),
    [
        ("Frederik Andersen", "andersen"),
        ("Andersen", "andersen"),
        ("Phillip Di Giuseppe", "di giuseppe"),
        ("Di Giuseppe, Phillip", "di giuseppe"),
        ("James van Riemsdyk", "van riemsdyk"),
        ("Jean-Gabriel Pageau", "pageau"),  # a hyphenated first name is one word
        ("Pageau, Jean-Gabriel", "pageau"),
        ("Smith, John, Jr.", "smith"),  # the first comma, as normalize_name splits
        ("Pierre-Luc Dubois", "dubois"),
        ("Mats Zuccarello-Aasen", "zuccarello aasen"),
        ("Frederik\u00a0Andersen", "andersen"),
        ("  ", ""),
        ("", ""),
    ],
)
def test_surname(raw: str, last: str) -> None:
    assert surname(raw) == last


# ---------------------------------------------------------------- name_matches (Players search)


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("mcd", "Connor McDavid"),
        ("connor mc", "Connor McDavid"),
        ("mcdavid connor", "Connor McDavid"),  # any word order
        ("MCDAVID", "Connor McDavid"),
        ("  connor   mcdavid ", "Connor McDavid"),
        ("Stützle", "Tim Stutzle"),  # accents either side
        ("stutzle", "Tim Stützle"),
        ("mcdavid", "McDavid, Connor"),  # the comma form
        ("connor mcdavid", "McDavid, Connor"),
        ("McDavid, Connor", "Connor McDavid"),
        ("o'reilly", "Ryan O'Reilly"),  # punctuation as normalize_name drops it
        ("oreilly", "Ryan O\N{RIGHT SINGLE QUOTATION MARK}Reilly"),
        ("ekman larsson", "Oliver Ekman-Larsson"),
        ("ekman-larsson", "Oliver Ekman-Larsson"),
        ("j.t.", "J.T. Compher"),
        ("connor connor", "Connor McDavid"),  # a repeated word needs only one place
        ("avid", "Connor McDavid"),  # inside a word, not only at its start
    ],
)
def test_every_query_word_inside_the_name_matches(query: str, name: str) -> None:
    assert name_matches(query, name)


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("crosby", "Connor McDavid"),  # an unrelated name
        ("mcdavdi", "Connor McDavid"),  # a misspelling: not fuzzy
        ("connor crosby", "Connor McDavid"),  # every word must match, not any
        ("crosby connor", "Connor McDavid"),
        ("connormcdavid", "Connor McDavid"),  # a word doesn't span the space
        ("mcdavid x", "Connor McDavid"),
        ("stutzlex", "Tim Stützle"),
        ("connor mcdavid", ""),
    ],
)
def test_a_query_word_missing_from_the_name_does_not_match(query: str, name: str) -> None:
    assert not name_matches(query, name)


def test_a_query_with_no_words_matches_everything() -> None:
    """Vacuously: no word is missing. Whether a blank query is a search at all is the
    caller's call (the Players screen treats it as no search)."""
    assert name_matches("", "Connor McDavid")
    assert name_matches(" !! ", "Connor McDavid")


NAME = st.lists(NAME_PART, min_size=1, max_size=4).map(" ".join)


@given(st.text(max_size=20), NAME)
def test_a_prepared_matcher_agrees_with_name_matches(query: str, name: str) -> None:
    """The Players screen normalizes the query once, then tests every row."""
    assert name_matcher(query)(name) == name_matches(query, name)


def test_a_prepared_matcher_normalizes_the_query_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import fha.domain.names as names

    seen: list[str] = []
    real = names.normalize_name

    def counting(raw: str) -> str:
        seen.append(raw)
        return real(raw)

    monkeypatch.setattr(names, "normalize_name", counting)
    matches = name_matcher("McDavid")
    assert [matches(n) for n in ("Connor McDavid", "Sidney Crosby")] == [True, False]
    assert seen == ["McDavid", "Connor McDavid", "Sidney Crosby"]


@given(NAME)
def test_a_name_matches_each_of_its_own_words(name: str) -> None:
    assert name_matches(name, name)
    for word in name.split():
        assert name_matches(word, name)


@given(NAME, st.text(max_size=20), st.text(max_size=12))
def test_adding_a_word_never_turns_a_miss_into_a_match(name: str, query: str, word: str) -> None:
    if not name_matches(query, name):
        assert not name_matches(f"{query} {word}", name)
        assert not name_matches(f"{word} {query}", name)


# ---------------------------------------------------------------- canonical_team


def test_there_are_32_teams() -> None:
    assert len(NHL_TEAMS) == 32
    assert "UTA" in NHL_TEAMS


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("TB", "TBL"),
        ("TBL", "TBL"),
        ("tbl", "TBL"),
        ("Tampa Bay", "TBL"),
        ("Tampa", "TBL"),
        ("Lightning", "TBL"),
        ("Tampa Bay Lightning", "TBL"),
        ("NJ", "NJD"),
        ("NJD", "NJD"),
        ("New Jersey", "NJD"),
        ("SJ", "SJS"),
        ("SJS", "SJS"),
        ("San Jose", "SJS"),
        ("LA", "LAK"),
        ("LAK", "LAK"),
        ("Los Angeles", "LAK"),
        ("Montréal", "MTL"),
        ("Montreal", "MTL"),
        ("MTL", "MTL"),
        ("Mon", "MTL"),
        ("Habs", "MTL"),
        ("St. Louis", "STL"),
        ("St Louis", "STL"),
        ("StL", "STL"),
        ("Was", "WSH"),
        ("WSH", "WSH"),
        ("Nsh", "NSH"),
        ("CBJ", "CBJ"),
        ("CLS", "CBJ"),
        ("Columbus", "CBJ"),
        ("Blue Jackets", "CBJ"),
        ("VGK", "VGK"),
        ("Vegas", "VGK"),
        ("Golden Knights", "VGK"),
        ("UTA", "UTA"),
        ("Utah", "UTA"),
        ("Utah Mammoth", "UTA"),
        ("Utah Hockey Club", "UTA"),
        ("NYR", "NYR"),
        ("NY Rangers", "NYR"),
        ("Rangers", "NYR"),
        ("NYI", "NYI"),
        ("Islanders", "NYI"),
        ("Edm", "EDM"),
        ("  edmonton  ", "EDM"),
        ("Maple Leafs", "TOR"),
        ("Leafs", "TOR"),
    ],
)
def test_canonical_team(raw: str, code: str) -> None:
    assert canonical_team(raw) == code


@pytest.mark.parametrize(
    "raw", ["New York", "NY", "", "  ", "XYZ", "Arizona", "ARI", "Hartford", "Free Agent", None]
)
def test_unknown_or_ambiguous_teams_are_none(raw: str | None) -> None:
    assert canonical_team(raw) is None


def test_a_spelling_shared_by_two_teams_is_refused() -> None:
    teams = {"AAA": ("Springfield", "Cats", ()), "BBB": ("Shelbyville", "Dogs", ("Springfield",))}
    with pytest.raises(ValueError, match="team spelling 'Springfield' is ambiguous"):
        team_spellings(teams)


def test_every_canonical_code_maps_to_itself() -> None:
    assert all(canonical_team(code) == code for code in NHL_TEAMS)


# ---------------------------------------------------------------- position_group


@pytest.mark.parametrize(
    ("raw", "group"),
    [
        ("C", PositionGroup.FORWARD),
        ("L", PositionGroup.FORWARD),
        ("R", PositionGroup.FORWARD),
        ("LW", PositionGroup.FORWARD),
        ("RW", PositionGroup.FORWARD),
        ("W", PositionGroup.FORWARD),
        ("F", PositionGroup.FORWARD),
        ("C/LW", PositionGroup.FORWARD),
        ("LW,RW", PositionGroup.FORWARD),
        ("c, lw", PositionGroup.FORWARD),
        ("Center", PositionGroup.FORWARD),
        ("Centre", PositionGroup.FORWARD),
        ("Left Wing", PositionGroup.FORWARD),
        ("Winger", PositionGroup.FORWARD),
        ("Forward", PositionGroup.FORWARD),
        ("D", PositionGroup.D),
        ("LD", PositionGroup.D),
        ("Defense", PositionGroup.D),
        ("Defence", PositionGroup.D),
        ("Defenseman", PositionGroup.D),
        ("G", PositionGroup.G),
        ("Goalie", PositionGroup.G),
        ("Goaltender", PositionGroup.G),
    ],
)
def test_position_group(raw: str, group: PositionGroup) -> None:
    assert position_group(raw) is group


# "Wing, Left": a comma separates positions, it never swaps words into "left wing".
@pytest.mark.parametrize(
    "raw", ["", "  ", "BN", "IR", "Util", "C/D", "F,G", "X", "Wing, Left", None]
)
def test_unknown_or_mixed_positions_are_none(raw: str | None) -> None:
    assert position_group(raw) is None


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("LA Kings", "LAK"),
        ("NJ Devils", "NJD"),
        ("TB Lightning", "TBL"),
        ("SJ Sharks", "SJS"),
        ("TBL Lightning", "TBL"),
        ("NYR Rangers", "NYR"),
        ("CBJ Blue Jackets", "CBJ"),
    ],
)
def test_a_code_with_the_nickname_is_the_team(raw: str, code: str) -> None:
    assert canonical_team(raw) == code


def test_only_codes_combine_with_the_nickname() -> None:
    assert canonical_team("CLS Blue Jackets") == "CBJ"  # a 3-letter alternate code
    assert canonical_team("Habs Canadiens") is None  # a short form, not a code
    assert canonical_team("Tampa Lightning") is None


# ---------------------------------------------------------------- row_key


@pytest.mark.parametrize(
    ("name", "position", "key"),
    [
        ("smith, bob", "LW", "bob smith|F"),
        ("Bob Smith", "C,LW", "bob smith|F"),
        ("Bob Smith", "D", "bob smith|D"),
        ("Bob Smith", "G", "bob smith|G"),
        ("Bob Smith", "", "bob smith|?"),
        ("Bob Smith", None, "bob smith|?"),
        ("Bob Smith", "C/D", "bob smith|?"),  # mixed groups: no group
    ],
)
def test_row_key_is_the_normalized_name_and_the_position_group(
    name: str, position: str | None, key: str
) -> None:
    assert row_key(name, position) == key


def test_the_free_agent_service_keys_rows_with_the_domain_row_key() -> None:
    """TO-1 moved the key into the domain; stored free-agent and sheet keys don't change."""
    from fha.services import free_agents

    assert free_agents.row_key is row_key
