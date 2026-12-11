"""The league sheet in the app: store, bind tabs, match rows in roster scope, report."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest

from fha.domain.matcher import NO_ALIASES, Aliases, Status
from fha.services.league_sheet import (
    COLLECTION,
    LATEST,
    TAB_BINDINGS,
    LeagueSheetServiceError,
    RosteredSalary,
    bind_tab,
    decode_sheet,
    encode_sheet,
    load_league_sheet,
    load_tab_bindings,
    match_tab,
    payrolls,
    read_league_sheet,
    rostered_salaries,
    suggest_bindings,
    tab_reports,
)
from fha.sources.league_sheet.parse import parse_sheet
from fha.sources.league_sheet.source import FakeLeagueSheet
from fha.sources.yahoo.models import Player, RosterEntry, Team
from fha.storage.memory import InMemoryRepository
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import confirm, current_binding, put_rows, stored_rows

T0 = 1_800_000_000.0


class Clock:
    def now(self) -> float:
        return T0


def yplayer(pid: str, name: str, team: str = "TB", pos: str = "C") -> Player:
    ptype = "G" if pos == "G" else "P"
    return Player(f"465.p.{pid}", pid, name, team, pos, (pos,), ptype)


ONE = Team(
    "465.l.8076.t.1",
    "Team 1",
    True,
    (
        RosterEntry(yplayer("1", "Ada Knight"), "C"),
        RosterEntry(yplayer("2", "Frederik Andersen", "Car", "G"), "G"),
        RosterEntry(yplayer("3", "Jake Oettinger", "Dal", "G"), "BN"),
        RosterEntry(yplayer("4", "Bo Stone", "Edm", "D"), "IR"),
        RosterEntry(yplayer("5", "Cy Wall", "Bos", "LW"), "LW"),
    ),
)
TWO = Team(
    "465.l.8076.t.2",
    "Team 2",
    False,
    (
        RosterEntry(yplayer("11", "Dee Hill", "Ott"), "C"),
        RosterEntry(yplayer("12", "Eve Moss", "Sea", "D"), "D"),
    ),
)

TAB_ONE = s.TeamTab(
    "Pinecone",
    [
        s.Player("Ada Knight", "C", "TBL", 5_000_000),
        s.Player("Andersen", "G", "CAR", 3_400_000),  # surname only
        s.Player("Oetterger", "G", "DAL", 8_250_000),  # a typo: review only
        s.Player("Zed Nobody", "C", "TBL", 900_000),  # not on the Yahoo roster
        s.Player("Cy Wall", "LW", "BOS", "???"),  # no numeric salary
    ],
    below=[s.IRRow("IR", s.Player("Bo Stone", "D", "EDM", 2_000_000))],
)
TAB_TWO = s.TeamTab(
    "Maple",
    [s.Player("Dee Hill", "C", "OTT", 1_000_000), s.Player("Moss, Eve", "D", "SEA", 2_000_000)],
)


def sheet() -> Any:
    return parse_sheet(s.grid(TAB_ONE, TAB_TWO))


async def test_the_parsed_sheet_is_stored_and_read_back() -> None:
    repo = InMemoryRepository()
    assert await load_league_sheet(repo) is None
    parsed = sheet()
    got = await read_league_sheet(repo, FakeLeagueSheet(parsed), Clock())
    assert got == parsed
    assert await load_league_sheet(repo) == (parsed, T0)
    assert decode_sheet(encode_sheet(parsed)) == parsed


def test_salary_exact_is_not_stored_so_a_stored_row_has_none() -> None:
    """TO-1: the codec is unchanged. Only a fresh parse has the unrounded salary."""
    fresh = parse_sheet(s.grid(s.TeamTab("Kiwis", [s.Player("Ann Able", salary=1_000_000.25)])))
    assert [r.salary_exact for r in fresh.tabs[0].rows] == [1_000_000.25]
    doc = encode_sheet(fresh)
    assert "salary_exact" not in json.dumps(doc)
    back = decode_sheet(doc)
    assert [(r.salary, r.salary_exact) for r in back.tabs[0].rows] == [(1_000_000, None)]
    assert back == fresh


async def test_no_contact_detail_is_ever_stored() -> None:
    repo = InMemoryRepository()
    await read_league_sheet(repo, FakeLeagueSheet(sheet()), Clock())
    stored = json.dumps(repo.collections)
    for secret in s.CONTACT:
        assert secret not in stored


def test_tabs_are_suggested_by_roster_overlap() -> None:
    assert suggest_bindings(sheet(), [ONE, TWO], NO_ALIASES) == {
        "Pinecone": ONE.team_key,
        "Maple": TWO.team_key,
    }


def test_no_suggestion_without_a_clear_majority_or_for_a_team_twice() -> None:
    parsed = parse_sheet(s.grid(TAB_TWO, s.TeamTab("Copy", TAB_TWO.players)))
    assert suggest_bindings(parsed, [ONE, TWO], NO_ALIASES) == {"Maple": None, "Copy": None}
    stranger = parse_sheet(s.grid(s.TeamTab("Odd", [s.Player("Q Q"), s.Player("Dee Hill")])))
    assert suggest_bindings(stranger, [ONE, TWO], NO_ALIASES) == {"Odd": TWO.team_key}  # 1 of 2
    lonely = parse_sheet(s.grid(s.TeamTab("Odd", [s.Player("Q Q"), s.Player("R R")])))
    assert suggest_bindings(lonely, [ONE, TWO], NO_ALIASES) == {"Odd": None}
    assert suggest_bindings(lonely, [], NO_ALIASES) == {"Odd": None}


async def test_binding_a_tab_and_one_team_per_tab() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    with pytest.raises(LeagueSheetServiceError, match="already bound to tab 'Pinecone'"):
        await bind_tab(repo, "Maple", ONE.team_key)
    await bind_tab(repo, "Pinecone", ONE.team_key)  # rebinding the same is fine
    assert await load_tab_bindings(repo) == {"Pinecone": ONE.team_key}
    await bind_tab(repo, "Pinecone", None)
    assert await load_tab_bindings(repo) == {}


def test_rows_match_within_the_roster_and_discrepancies_are_reported() -> None:
    tab = sheet().tab("Pinecone")
    report = match_tab(tab, ONE, NO_ALIASES, {})
    by_name = {m.row.name: m for m in report.rows}
    assert by_name["Ada Knight"].player_id == "1"
    assert (by_name["Andersen"].player_id, by_name["Andersen"].how) == ("2", "auto:surname")
    oet = by_name["Oetterger"]
    assert oet.player_id is None
    assert oet.result is not None
    assert oet.result.status is Status.REVIEW
    assert oet.result.candidates[0].candidate.name == "Jake Oettinger"
    assert by_name["Bo Stone"].row.counted is False
    assert [p.name for p in report.missing_from_tab] == ["Jake Oettinger"]
    assert [r.name for r in report.not_on_roster] == ["Oetterger", "Zed Nobody"]
    # Counted, matched, numeric: Knight + Andersen (Wall's is "???", Stone is IR).
    assert report.matched_counted_total == 8_400_000
    assert report.payroll == tab.payroll
    assert report.payroll_differs  # the unmatched counted rows are missing from the sum
    assert report.has_discrepancies


def test_a_clean_tab_has_no_discrepancies() -> None:
    report = match_tab(sheet().tab("Maple"), TWO, NO_ALIASES, {})
    assert [m.player_id for m in report.rows] == ["11", "12"]
    assert not report.has_discrepancies
    assert report.payroll == 3_000_000


def test_an_unbound_tab_has_no_payroll_and_no_discrepancies_yet() -> None:
    report = match_tab(sheet().tab("Maple"), None, NO_ALIASES, {})
    assert report.team_key is None
    assert report.payroll is None
    assert not report.has_discrepancies
    assert all(m.player_id is None for m in report.rows)


def test_an_unrecognized_tab_has_no_payroll() -> None:
    broken = s.TeamTab("Broken", [s.Player("Dee Hill")], payroll_formula="=F7+F8")
    tab = parse_sheet(s.grid(broken)).tab("Broken")
    assert tab is not None
    assert tab.status == "unrecognized"
    assert match_tab(tab, TWO, NO_ALIASES, {}).payroll is None


def test_two_rows_on_one_player_trust_neither() -> None:
    twice = s.TeamTab("Twice", [s.Player("Dee Hill", "C", "OTT"), s.Player("Hill", "C", "OTT")])
    report = match_tab(parse_sheet(s.grid(twice)).tab("Twice"), TWO, NO_ALIASES, {})
    assert [m.player_id for m in report.rows] == [None, None]
    assert [p.name for p in report.missing_from_tab] == ["Dee Hill", "Eve Moss"]


def test_missing_players_in_an_ir_slot_are_marked() -> None:
    """League rule (owner, 2026-10-30): IR players must still be listed on the tab, but
    they don't count against the cap, so a missing one is flagged and labelled."""
    report = match_tab(sheet().tab("Maple"), replace(ONE, roster=ONE.roster[3:4]), NO_ALIASES, {})
    assert [p.name for p in report.missing_from_tab] == ["Bo Stone"]
    assert report.in_ir_slot == frozenset({"4"})
    healthy = match_tab(sheet().tab("Maple"), replace(ONE, roster=ONE.roster[4:]), NO_ALIASES, {})
    assert healthy.in_ir_slot == frozenset()


def test_aliases_apply_in_roster_scope() -> None:
    odd = s.TeamTab("Odd", [s.Player("Evie Mossberg", "D")])
    aliases = Aliases().with_alias("Eve Moss", "Evie Mossberg")
    report = match_tab(parse_sheet(s.grid(odd)).tab("Odd"), TWO, aliases, {})
    assert report.rows[0].player_id == "12"


async def test_reports_persist_automatic_matches_once() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    first = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    assert set((await stored_rows(repo))["Pinecone"]) == {
        "ada knight|F",
        "andersen|G",
        "cy wall|F",
        "bo stone|D",
    }
    again = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    assert again == first
    assert [r.team_key for r in first] == [ONE.team_key, None]


async def test_a_confirmed_row_keeps_its_player_and_rebinding_the_tab_forgets_rows() -> None:
    repo = InMemoryRepository()
    with pytest.raises(LeagueSheetServiceError, match="isn't bound"):
        await confirm(repo, "Pinecone", "oetterger|G", "3")
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await confirm(repo, "Pinecone", "oetterger|G", "3")
    [report, _] = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    oet = next(m for m in report.rows if m.row.name == "Oetterger")
    assert (oet.player_id, oet.how) == ("3", "confirmed")
    assert report.missing_from_tab == ()
    await bind_tab(repo, "Pinecone", TWO.team_key)
    assert "Pinecone" not in await stored_rows(repo)


async def test_a_bound_player_who_left_the_roster_is_matched_again() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Maple", TWO.team_key)
    await confirm(repo, "Maple", "dee hill|F", "999")  # no longer on the roster
    [_, report] = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    assert report.rows[0].player_id == "11"
    assert (await stored_rows(repo))["Maple"]["dee hill|F"] == {
        "player_id": "11",
        "how": "auto:exact",
    }


async def test_salaries_and_payrolls_for_the_app() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    reports = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    salaries = rostered_salaries(reports)
    assert salaries["1"] == RosteredSalary(5_000_000, True, "Pinecone")
    assert salaries["4"] == RosteredSalary(2_000_000, False, "Pinecone")  # IR: not counted
    assert salaries["5"] == RosteredSalary(None, True, "Pinecone")  # "???"
    assert "3" not in salaries  # the typo row awaits review
    assert payrolls(reports) == {
        ONE.team_key: sheet().tab("Pinecone").payroll,
        TWO.team_key: 3_000_000,
    }


async def test_stored_sheet_document_shape() -> None:
    repo = InMemoryRepository()
    await read_league_sheet(repo, FakeLeagueSheet(sheet()), Clock())
    doc = await repo.get(COLLECTION, LATEST)
    assert doc is not None
    assert set(doc) == {"read_at", "sheet"}


async def test_rebinding_a_tab_to_the_same_team_keeps_confirmed_rows() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await confirm(repo, "Pinecone", "oetterger|G", "3")
    await bind_tab(repo, "Pinecone", ONE.team_key)  # e.g. the Admin form saved again
    [report, _] = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    oet = next(m for m in report.rows if m.row.name == "Oetterger")
    assert (oet.player_id, oet.how) == ("3", "confirmed")


def test_a_cap_that_differs_from_the_summary_is_a_discrepancy() -> None:
    tab = sheet().tab("Maple")
    assert tab is not None
    stale = replace(tab, cap=95_000_000)
    report = match_tab(stale, TWO, NO_ALIASES, {}, sheet_cap=s.CAP)
    assert report.cap_differs
    assert report.has_discrepancies
    fine = match_tab(tab, TWO, NO_ALIASES, {}, sheet_cap=s.CAP)
    assert not fine.cap_differs
    assert not match_tab(stale, TWO, NO_ALIASES, {}).cap_differs  # no summary cap known


async def test_tab_reports_check_each_cap_against_the_sheets() -> None:
    parsed = sheet()
    stale = replace(parsed, tabs=(replace(parsed.tabs[0], cap=1), parsed.tabs[1]))
    [first, second] = await tab_reports(InMemoryRepository(), stale, [ONE, TWO], NO_ALIASES)
    assert (first.cap_differs, second.cap_differs) == (True, False)


def test_a_bound_but_unrecognized_tab_reports_no_row_discrepancies() -> None:
    broken = s.TeamTab("Broken", [s.Player("Dee Hill")], payroll_formula="=F7+F8")
    tab = parse_sheet(s.grid(broken)).tab("Broken")
    assert tab is not None
    report = match_tab(tab, TWO, NO_ALIASES, {})
    assert report.team_key == TWO.team_key
    assert (report.missing_from_tab, report.not_on_roster, report.payroll) == ((), (), None)
    assert not report.has_discrepancies


def test_unknown_team_strings_are_listed() -> None:
    odd = s.TeamTab(
        "Odd", [s.Player("Dee Hill", team="Hamilton"), s.Player("Eve Moss", team="SEA")]
    )
    report = match_tab(parse_sheet(s.grid(odd)).tab("Odd"), TWO, NO_ALIASES, {})
    assert report.unknown_teams == ("Hamilton",)
    assert match_tab(parse_sheet(s.grid(odd)).tab("Odd"), None, NO_ALIASES, {}).unknown_teams == (
        "Hamilton",
    )


def test_two_rows_on_one_player_are_offered_that_player_for_review() -> None:
    twice = s.TeamTab("Twice", [s.Player("Dee Hill", "C", "OTT"), s.Player("Hill", "C", "OTT")])
    report = match_tab(parse_sheet(s.grid(twice)).tab("Twice"), TWO, NO_ALIASES, {})
    for m in report.rows:
        assert m.result is not None
        assert m.result.status is Status.AMBIGUOUS
        assert [c.candidate.player_id for c in m.result.candidates] == ["11"]


@pytest.mark.parametrize(
    ("payroll", "differs"),
    [(3_000_001, False), (2_999_999, False), (3_000_002, True), (2_999_998, True)],
)
def test_rounding_to_whole_dollars_is_not_a_discrepancy(payroll: int, differs: bool) -> None:
    tab = sheet().tab("Maple")
    assert tab is not None
    report = match_tab(replace(tab, payroll=payroll), TWO, NO_ALIASES, {})
    assert report.matched_counted_total == 3_000_000
    assert report.summed_rows == 2
    assert report.payroll_differs is differs


def test_a_stored_negative_amount_reads_back_as_unknown() -> None:
    """M4R3A-2: a sheet stored before the parser refused negatives must not crash the
    screens (Admin included, where the sheet is re-uploaded)."""
    doc = encode_sheet(sheet())
    doc["cap"] = -1
    doc["tabs"][0]["payroll"] = -2
    doc["tabs"][0]["cap"] = -3
    doc["tabs"][0]["rows"][0]["salary"] = -500_000
    back = decode_sheet(doc)
    assert (back.cap, back.tabs[0].payroll, back.tabs[0].cap) == (None, None, None)
    assert back.tabs[0].rows[0].salary is None
    assert back.tabs[0].rows[1].salary == sheet().tabs[0].rows[1].salary  # others untouched
    assert decode_sheet(encode_sheet(sheet())) == sheet()


async def test_the_writer_fields_round_trip_and_default_in_an_old_document() -> None:
    tab = sheet().tabs[0]
    full = replace(
        tab,
        sheet_id=7,
        header_row=6,
        name_column="C",
        position_column="D",
        team_column=None,
        blank_rows=(9, 10),
        empty_ir_rows=((12, "IR+"),),
        rows=(replace(tab.rows[0], has_formula=True, negative_salary=True), *tab.rows[1:]),
    )
    stored = replace(sheet(), tabs=(full, *sheet().tabs[1:]))
    assert decode_sheet(encode_sheet(stored)) == stored
    # ...and through a store with Firestore's rules (no list in a list).
    repo = InMemoryRepository()
    await read_league_sheet(repo, FakeLeagueSheet(stored), Clock())
    assert await load_league_sheet(repo) == (stored, T0)
    old = encode_sheet(sheet())
    for key in ("sheet_id", "header_row", "name_column", "position_column", "team_column"):
        del old["tabs"][0][key]
    del old["tabs"][0]["blank_rows"], old["tabs"][0]["empty_ir_rows"], old["tabs"][0]["ir_block"]
    for row in old["tabs"][0]["rows"]:
        del row["has_formula"], row["negative_salary"]
    back = decode_sheet(old).tabs[0]
    assert (back.sheet_id, back.name_column, back.blank_rows, back.empty_ir_rows) == (
        None,
        None,
        (),
        (),
    )
    assert back.ir_block is None
    assert not back.rows[0].has_formula


async def test_rows_the_app_wrote_are_bound_and_nothing_bound_writes_nothing() -> None:
    from fha.services.league_sheet import bind_written_rows

    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    binding = await current_binding(repo, "Pinecone")
    before = await repo.get(COLLECTION, TAB_BINDINGS)
    assert await bind_written_rows(repo, "Pinecone", {}, binding)
    assert await repo.get(COLLECTION, TAB_BINDINGS) == before
    assert await bind_written_rows(repo, "Pinecone", {"knight ada|F": "1"}, binding)
    assert await stored_rows(repo) == {
        "Pinecone": {"knight ada|F": {"player_id": "1", "how": "written"}}
    }


# ---------------------------------------------------------------- competing binding writers


class Interleaved(InMemoryRepository):
    """Runs ``between`` once: right after the page's first read of the bindings
    (``at="read"``), or just before its conditional write of them (``at="write"``)."""

    def __init__(self, at: str) -> None:
        super().__init__()
        self.at = at
        self.between: Callable[[], Awaitable[None]] | None = None

    async def _run(self) -> None:
        if self.between is not None:
            hook, self.between = self.between, None
            await hook()

    async def get(self, collection: str, doc_id: str) -> Any:
        doc = await super().get(collection, doc_id)
        if self.at == "read" and doc_id == TAB_BINDINGS:
            await self._run()
        return doc

    async def put_if(self, collection: str, doc_id: str, doc: Any, version: Any) -> None:
        if self.at == "write" and doc_id == TAB_BINDINGS:
            await self._run()
        await super().put_if(collection, doc_id, doc, version)


@pytest.mark.parametrize("at", ["read", "write"])
async def test_a_confirm_while_a_page_matches_survives_the_page_saving_its_matches(
    at: str,
) -> None:
    """TO-P4: the page reads the old bindings, the owner's confirm commits, then
    the page saves its new (unrelated) automatic matches; the confirm stands."""
    repo = Interleaved(at)
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)

    async def owner_confirms() -> None:
        await confirm(repo, "Pinecone", "oetterger|G", "3")

    repo.between = owner_confirms
    await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    assert repo.between is None  # the competing write did run in between
    entries = await stored_rows(repo)
    assert entries["Pinecone"]["oetterger|G"] == {"player_id": "3", "how": "confirmed"}
    assert entries["Pinecone"]["ada knight|F"] == {"player_id": "1", "how": "auto:exact"}
    assert entries["Maple"]["dee hill|F"] == {"player_id": "11", "how": "auto:exact"}


@pytest.mark.parametrize("at", ["read", "write"])
async def test_a_page_never_overwrites_an_entry_changed_since_its_read(at: str) -> None:
    """The page's new match for a row stands only where the stored entry is still
    what the page matched against: an entry the owner changed meanwhile stays."""
    repo = Interleaved(at)
    await bind_tab(repo, "Maple", TWO.team_key)
    await confirm(repo, "Maple", "dee hill|F", "999")  # left the roster: re-matched

    async def owner_confirms_again() -> None:
        await confirm(repo, "Maple", "dee hill|F", "12")

    repo.between = owner_confirms_again
    await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    entries = await stored_rows(repo)
    assert entries["Maple"]["dee hill|F"] == {"player_id": "12", "how": "confirmed"}
    # The page matched 12 at Eve's row too, but 12 is now bound at another key of the
    # tab: an automatic save binds a player once per tab (plan tab-order §0.9, F3).
    assert "eve moss|D" not in entries["Maple"]


@pytest.mark.parametrize("stale", [False, True])
async def test_a_page_never_resurrects_a_key_moved_since_its_read(stale: bool) -> None:
    """The arranger moves player 11 from key K to K' while a page (matching the
    older stored sheet, still at K) saves other matches: K stays absent. With a
    stale binding at K, the page's new match for K is skipped too."""
    repo = Interleaved("read")
    await bind_tab(repo, "Maple", TWO.team_key)
    if stale:
        await confirm(repo, "Maple", "dee hill|F", "999")
    else:
        await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)  # K -> 11
    await bind_tab(repo, "Pinecone", ONE.team_key)  # so the page has new matches to save

    async def arranger_moves() -> None:
        entries = await stored_rows(repo)
        maple = dict(entries["Maple"])
        maple["hill dee|F"] = {"player_id": "11", "how": "rebound"}
        del maple["dee hill|F"]
        await put_rows(repo, entries | {"Maple": maple})

    repo.between = arranger_moves
    await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    entries = await stored_rows(repo)
    assert "dee hill|F" not in entries["Maple"]
    assert entries["Maple"]["hill dee|F"]["player_id"] == "11"
    assert entries["Pinecone"]["ada knight|F"] == {"player_id": "1", "how": "auto:exact"}


class ReadOrder(InMemoryRepository):
    """Records each get, so a test can see the sheet read before the bindings."""

    def __init__(self) -> None:
        super().__init__()
        self.gets: list[str] = []

    async def get(self, collection: str, doc_id: str) -> Any:
        self.gets.append(doc_id)
        return await super().get(collection, doc_id)


async def test_a_page_on_an_old_stored_sheet_cant_restore_a_key_the_arranger_moved() -> None:
    """The arranger moved player 11 from Dee Hill's key K to K'; a page still on the
    stored sheet from before (row at K) reads the sheet first and the bindings last,
    matches 11 at K, and saves nothing: 11 is bound at K' (plan tab-order §0.9, F3)."""
    repo = ReadOrder()
    await read_league_sheet(repo, FakeLeagueSheet(sheet()), Clock())  # the old sheet
    await bind_tab(repo, "Maple", TWO.team_key)
    await put_rows(repo, {"Maple": {"hill dee|F": {"player_id": "11", "how": "auto:exact"}}})
    repo.gets.clear()
    stored = await load_league_sheet(repo)
    assert stored is not None
    [_, report] = await tab_reports(repo, stored[0], [ONE, TWO], NO_ALIASES)
    assert repo.gets[0] == LATEST  # the sheet first
    assert TAB_BINDINGS in repo.gets[1:]  # the bindings last
    assert report.rows[0].player_id == "11"  # still matched on every page
    assert (await stored_rows(repo))["Maple"] == {
        "hill dee|F": {"player_id": "11", "how": "auto:exact"},
        "eve moss|D": {"player_id": "12", "how": "auto:normalized"},
    }


async def test_a_suppressed_save_deletes_the_entry_naming_another_player() -> None:
    """K holds 999 (left the roster) and the page matches K's row to 11, already
    bound at K': nothing is saved for 11, and K's entry goes in the same update,
    so it can't later prove the row a drop of 999. A confirm still binds 11 at K."""
    repo = InMemoryRepository()
    await bind_tab(repo, "Maple", TWO.team_key)
    held = {"player_id": "11", "how": "confirmed"}
    await put_rows(
        repo,
        {"Maple": {"dee hill|F": {"player_id": "999", "how": "confirmed"}, "hill dee|F": held}},
    )
    await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    maple = (await stored_rows(repo))["Maple"]
    assert "dee hill|F" not in maple
    assert maple["hill dee|F"] == held
    await confirm(repo, "Maple", "dee hill|F", "11")  # explicit confirms are unaffected
    assert (await stored_rows(repo))["Maple"]["dee hill|F"] == held


async def test_binding_a_tab_meanwhile_is_kept_and_a_taken_team_is_refused_on_fresh_entries() -> (
    None
):
    class Racing(InMemoryRepository):
        between: Callable[[], Awaitable[None]] | None = None

        async def put_if(self, collection: str, doc_id: str, doc: Any, version: Any) -> None:
            if doc_id == TAB_BINDINGS and self.between is not None:
                hook, self.between = self.between, None
                await hook()
            await super().put_if(collection, doc_id, doc, version)

    repo = Racing()

    async def other_binds() -> None:
        await bind_tab(repo, "Maple", TWO.team_key)

    repo.between = other_binds
    await bind_tab(repo, "Pinecone", ONE.team_key)
    assert await load_tab_bindings(repo) == {"Pinecone": ONE.team_key, "Maple": TWO.team_key}

    await bind_tab(repo, "Pinecone", None)  # team ONE is free when Maple reads

    async def other_takes_the_team() -> None:
        await bind_tab(repo, "Other", ONE.team_key)

    repo.between = other_takes_the_team
    with pytest.raises(LeagueSheetServiceError, match="already bound to tab 'Other'"):
        await bind_tab(repo, "Maple", ONE.team_key)
    assert repo.between is None
    assert await load_tab_bindings(repo) == {"Maple": TWO.team_key, "Other": ONE.team_key}
