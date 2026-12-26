"""Left and disputed rows (plan docs/plans/stale-row-salary.md §2.1): a stored entry that
names a player off the roster never lets the owner's row pass to somebody else."""

from dataclasses import replace
from typing import Any

import pytest

from fha.domain.matcher import NO_ALIASES, Aliases, Status
from fha.services.aliases import add_alias
from fha.services.free_agents import row_key
from fha.services.league_sheet import (
    DISPUTED,
    ENTRY_CHANGED,
    LeagueSheetServiceError,
    RowMatch,
    TabReport,
    confirm_row,
    load_row_bindings,
    match_tab,
    read_league_sheet,
    rostered_salaries,
    tab_reports,
)
from fha.services.league_view import load_salaries
from fha.services.sheet_auto import REASONS
from fha.services.sheet_update import (
    WRITE_ATTEMPTS,
    WriteJournal,
    build_update,
    prepare_update,
    write_update,
)
from fha.sources.league_sheet.models import LeagueSheetError
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.sources.yahoo.models import RosterEntry, Team
from fha.storage.memory import InMemoryRepository
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import (
    BeforeLastCheck,
    CountingRepository,
    confirm,
    current_binding,
    put_rows,
    stored_rows,
)
from tests.unit.services.test_league_sheet_service import ONE, TAB_ONE, TAB_TWO, TWO, yplayer
from tests.unit.services.test_sheet_arrange_service import SYNCED
from tests.unit.services.test_sheet_arrange_write import ARRANGED, OLD_KEY, arrange, planned_repo
from tests.unit.services.test_sheet_auto import OLD, OLD_TAB, Sheet, setup
from tests.unit.services.test_sheet_auto_arrange import consented, run
from tests.unit.services.test_sheet_update_service import (
    Clock,
    Reads,
    bound_repo,
    live,
    snapshot,
)

ADA = row_key("Ada Knight", "C")
ANDERSEN = row_key("Andersen", "G")
ADDIE = row_key("Addie Kay", "C")
GONE = {"player_id": "88", "how": "confirmed"}


def pinecone(*players: s.Player) -> Any:
    return live(replace(TAB_ONE, players=list(players), below=[]), TAB_TWO)


def entry(player_id: str) -> dict[str, str]:
    return {"player_id": player_id, "how": "confirmed"}


async def left_repo(rows: dict[str, Any], repo: Any = None) -> Any:
    repo = await bound_repo() if repo is None else repo
    await put_rows(repo, {"Pinecone": rows})
    return repo


async def report_of(
    repo: Any,
    sheet: Any,
    teams: Any = (ONE, TWO),
    aliases: Aliases = NO_ALIASES,
    *,
    fresh: bool = True,
) -> TabReport:
    """The owner's tab's report, by default as a check with a fresh roster and sheet makes it."""
    [mine, _] = await tab_reports(repo, sheet, teams, aliases, save_disputes=fresh)
    return mine


async def pine(repo: Any) -> dict[str, Any]:
    return dict((await stored_rows(repo))["Pinecone"])


def row_of(report: TabReport, key: str) -> RowMatch:
    [m] = [m for m in report.rows if m.key == key]
    return m


@pytest.mark.parametrize(
    ("row", "key", "player_id"),
    [
        (s.Player("Andersen", "G", "CAR", 3_000_000), ANDERSEN, "2"),
        (s.Player("Ada Knight", "C", "TBL", 3_000_000), ADA, "1"),
        (s.Player("Addie Kay", "C", "TBL", 3_000_000), ADDIE, "1"),
    ],
    ids=["surname", "namesake", "alias"],
)
async def test_the_cascade_never_hands_a_left_row_to_a_roster_player(
    row: s.Player, key: str, player_id: str
) -> None:
    aliases = Aliases().with_alias("Ada Knight", "Addie Kay")
    sheet = pinecone(row)
    fresh = await report_of(await bound_repo(), sheet, aliases=aliases)
    assert row_of(fresh, key).player_id == player_id  # without the entry, the cascade matches

    repo = await left_repo({key: GONE})
    report = await report_of(repo, sheet, aliases=aliases)
    m = row_of(report, key)
    assert (m.player_id, m.left, m.disputed, m.stored) == (None, True, True, GONE)
    assert m.result is not None
    assert m.result.status is Status.REVIEW
    assert [c.candidate.player_id for c in m.result.candidates] == [player_id]
    assert player_id in {p.player_id for p in report.missing_from_tab}
    assert set(rostered_salaries([report])) == set()  # nobody gets the row's salary
    assert await pine(repo) == {key: DISPUTED}


async def test_a_left_row_retyped_to_a_near_name_is_disputed() -> None:
    key = row_key("Oetterger", "G")
    repo = await left_repo({key: GONE})
    m = row_of(await report_of(repo, pinecone(s.Player("Oetterger", "G", "DAL", 1))), key)
    assert m.disputed
    assert m.result is not None
    assert m.result.candidates[0].candidate.name == "Jake Oettinger"
    assert await pine(repo) == {key: DISPUTED}


async def test_a_left_row_naming_nobody_on_the_roster_stays_a_drop_with_its_entry() -> None:
    key = row_key("Zed Nobody", "C")
    repo = await left_repo({key: GONE})
    m = row_of(await report_of(repo, pinecone(s.Player("Zed Nobody", "C", "TBL", 1))), key)
    assert (m.player_id, m.left, m.disputed) == (None, True, False)
    assert m.result is not None
    assert m.result.status is Status.UNMATCHED
    assert await pine(repo) == {key: GONE}  # still proves the drop
    assert await load_row_bindings(repo, "Pinecone") == {key: "88"}


async def test_a_disputed_row_doesnt_take_the_player_from_his_own_row() -> None:
    his = s.Player("Knight, A.", "C", "TBL", 5_000_000)
    repo = await left_repo({ADA: GONE, row_key("Knight, A.", "C"): entry("1")})
    report = await report_of(repo, pinecone(s.Player("Ada Knight", "C", "TBL", 1), his))
    assert row_of(report, row_key("Knight, A.", "C")).player_id == "1"
    assert row_of(report, ADA).disputed


TWO_ROWS = {
    ADA: s.Player("Ada Knight", "C", "TBL", 1_000_000),
    ADDIE: s.Player("Addie Kay", "C", "TBL", 2_000_000),  # the same player, by alias
}


@pytest.mark.parametrize("reads", ["one read", "successive reads"])
async def test_two_disputed_rows_on_one_tab_both_name_nobody(reads: str) -> None:
    aliases = Aliases().with_alias("Ada Knight", "Addie Kay")
    if reads == "one read":
        repo = await left_repo({ADA: GONE, ADDIE: entry("89")})
    else:
        repo = await left_repo({ADA: GONE})
        await report_of(repo, pinecone(TWO_ROWS[ADA]), aliases=aliases)
        assert await pine(repo) == {ADA: DISPUTED}
        await put_rows(repo, {"Pinecone": {ADA: DISPUTED, ADDIE: entry("89")}})
    sheet = pinecone(*TWO_ROWS.values())
    for _ in range(2):  # and a further page changes nothing
        report = await report_of(repo, sheet, aliases=aliases)
        assert [(m.player_id, m.disputed) for m in report.rows] == [(None, True)] * 2
        assert await pine(repo) == {ADA: DISPUTED, ADDIE: DISPUTED}
    assert await load_row_bindings(repo, "Pinecone") == {}

    writer = FakeLeagueSheetWriter()
    snap = await snapshot()
    await add_alias(repo, "Ada Knight", "Addie Kay")
    update = await prepare_update(repo, snap, sheet)
    assert update.plan is not None
    assert [r for r in update.plan.refusals if "may be another player's" in r] == [
        "row 7 (Ada Knight) may be another player's: tick “drop this row” to add the new "
        "player at the known cap hit",
        "row 8 (Addie Kay) may be another player's: tick “drop this row” to add the new "
        "player at the known cap hit",
    ]
    result = await write_update(
        repo,
        Clock(),
        Reads(sheet, sheet),
        writer,
        snap,
        update.digest,
        journal=WriteJournal(repo, "manual"),
    )
    assert result.kind == "refused"
    assert writer.writes == []


async def test_a_settled_dispute_is_not_saved_again() -> None:
    repo = CountingRepository()
    await put_rows(repo, {})
    doc = {"entries": {"Pinecone": ONE.team_key}, "rows": {"Pinecone": {ADA: DISPUTED}}}
    await repo.put("league_sheet", "tab_bindings", doc)
    writes = repo.writes
    await report_of(repo, pinecone(TWO_ROWS[ADA]))
    assert repo.writes == writes


@pytest.mark.parametrize("disputed", [False, True], ids=["undisputed", "disputed"])
async def test_a_returned_player_gets_back_only_an_undisputed_row(disputed: bool) -> None:
    # The row names the returned player outright; "88" is his ID.
    back = replace(ONE, roster=(RosterEntry(yplayer("88", "Zed Nobody"), "C"), *ONE.roster))
    key = row_key("Zed Nobody", "C")
    repo = await left_repo({key: dict(DISPUTED) if disputed else GONE})
    report = await report_of(repo, pinecone(s.Player("Zed Nobody", "C", "TBL", 1)), (back, TWO))
    m = row_of(report, key)
    assert (m.player_id, m.how) == ((None, None) if disputed else ("88", "confirmed"))
    assert m.left is disputed
    assert await pine(repo) == {key: DISPUTED if disputed else GONE}


def test_nobody_is_never_a_player_even_on_a_roster_with_a_blank_id() -> None:
    blank = replace(ONE, roster=(RosterEntry(yplayer("", "Ghost"), "C"),))
    tab = pinecone(s.Player("Zed Nobody", "C", "TBL", 1)).tab("Pinecone")
    key = row_key("Zed Nobody", "C")
    m = row_of(match_tab(tab, blank, NO_ALIASES, {key: DISPUTED}), key)
    assert (m.player_id, m.left) == (None, True)


async def test_another_tabs_left_row_is_matched_by_name_and_its_entry_replaced() -> None:
    repo = await bound_repo()
    key = row_key("Dee Hill", "C")
    await put_rows(repo, {"Maple": {key: GONE}})
    [_, maple] = await tab_reports(repo, live(TAB_ONE, TAB_TWO), (ONE, TWO), NO_ALIASES)
    m = row_of(maple, key)
    assert (m.player_id, m.left, m.disputed) == ("11", True, False)
    assert (await stored_rows(repo))["Maple"][key]["player_id"] == "11"


# ---------------------------------------------------------------- who saves a dispute


async def test_a_page_with_an_older_roster_leaves_the_apps_new_row_alone() -> None:
    """The app has just written player 2's row; the page's cached roster still has the
    namesake he replaced (SR-R1 F3)."""
    key = row_key("Andersen, Frederik", "G")
    written = {"player_id": "2", "how": "written"}
    repo = await left_repo({key: written})
    sheet = pinecone(
        s.Player("Andersen, Frederik", "G", "Car", 3_400_000),
        s.Player("Ada Knight", "C", "TBL", 5_000_000),
    )
    await read_league_sheet(repo, Reads(sheet), Clock())
    namesake = RosterEntry(yplayer("22", "Frederik Andersen", "Car", "G"), "G")
    older = replace(ONE, roster=(ONE.roster[0], namesake, *ONE.roster[2:]))

    _, [mine, _] = await load_salaries(repo, await snapshot((older, TWO)))
    assert row_of(mine, key).disputed  # still withheld from the namesake
    assert row_of(mine, key).player_id is None
    bound = await pine(repo)
    assert bound[key] == written
    assert bound[ADA]["player_id"] == "1"  # another automatic match is saved as before

    m = row_of(await report_of(repo, sheet), key)
    assert (m.player_id, m.how, m.disputed) == ("2", "written", False)


async def test_a_preview_saves_no_dispute_and_the_confirms_own_plan_does() -> None:
    repo = await left_repo({ADA: GONE})
    sheet, snap, writer = pinecone(TWO_ROWS[ADA]), await snapshot(), FakeLeagueSheetWriter()
    update = await prepare_update(repo, snap, sheet)
    assert [r.status for r in update.rows] == ["review"]
    assert await pine(repo) == {ADA: GONE}
    result = await write_update(repo, Clock(), Reads(sheet), writer, snap, update.digest)
    assert (result.kind, writer.writes) == ("refused", [])
    assert await pine(repo) == {ADA: DISPUTED}


# ---------------------------------------------------------------- automatic writes


async def test_the_automatic_check_saves_a_dispute_from_its_fresh_read_only() -> None:
    app = await setup(RETYPED, bindings={RETYPED_KEY: "99", row_key("Zed Nobody", "C"): "98"})
    unreadable = Sheet(LeagueSheetError("HTTP 503"))
    result = await app.run(unreadable, FakeLeagueSheetWriter())
    assert result is not None
    assert (result.code, unreadable.calls) == ("sheet_unreadable", 1)  # it saw the stored sheet
    assert (await pine(app.repo))[RETYPED_KEY]["player_id"] == "99"

    app.clock.t += 60
    await app.save_generation()
    fresh = Sheet(RETYPED)
    result = await app.run(fresh, FakeLeagueSheetWriter())
    assert result is not None
    assert (result.code, fresh.calls) == ("refusal", 1)  # refused before the write's own read
    assert (await pine(app.repo))[RETYPED_KEY] == DISPUTED


RETYPED = live(
    replace(
        OLD_TAB,
        players=[
            *OLD_TAB.players[:2],
            s.Player("Oetterger", "G", "DAL", 100),
            *OLD_TAB.players[3:],
        ],
    ),
    TAB_TWO,
)
RETYPED_KEY = row_key("Oetterger", "G")


@pytest.mark.parametrize("matching", ["on the roster", "left too"])
async def test_a_retyped_row_is_never_written_automatically(matching: str) -> None:
    app = await setup(RETYPED, bindings={RETYPED_KEY: "99", row_key("Zed Nobody", "C"): "98"})
    await tab_reports(app.repo, RETYPED, [ONE, TWO], NO_ALIASES, save_disputes=True)
    assert (await stored_rows(app.repo))["Pinecone"][RETYPED_KEY] == DISPUTED
    gone = ("3",) if matching == "left too" else ()
    roster = tuple(e for e in ONE.roster if e.player.player_id not in gone)
    app.yahoo_now(replace(ONE, roster=roster), TWO)
    writer = FakeLeagueSheetWriter()
    result = await app.run(Sheet(RETYPED, RETYPED), writer)
    assert result is not None
    assert (result.outcome, writer.writes) == ("skipped", [])
    if matching == "left too":
        assert result.code == "unidentified_drop"
        assert "row 9 isn't matched" in result.reason
    else:
        assert "row 9 (Oetterger) may be another player's" in result.reason


async def test_the_tick_drops_a_disputed_row_and_adds_the_player_at_the_known_cap_hit() -> None:
    repo = await left_repo({ADA: GONE})
    sheet = pinecone(TWO_ROWS[ADA])
    team = replace(ONE, roster=ONE.roster[:1])
    snap = await snapshot((team, TWO))
    reports = await tab_reports(repo, sheet, snap.teams, NO_ALIASES)
    update = build_update(snap, sheet, reports, {"1": 980_000}, ticked=(7,))
    assert update.plan is not None
    assert update.plan.ok, update.plan.refusals
    assert [(c.action, c.name) for c in update.plan.changes] == [
        ("drop", "Ada Knight"),
        ("add", "Knight, Ada"),
    ]
    assert update.plan.payroll_after == 980_000


# ---------------------------------------------------------------- races


async def dispute_andersen(repo: Any) -> None:
    """Another fresh check, with player 2 gone and a namesake on the roster, finds the row
    the arrange is moving disputed."""
    namesake = RosterEntry(yplayer("22", "Frederik Andersen", "Car", "G"), "G")
    other: Team = replace(ONE, roster=(ONE.roster[0], namesake, *ONE.roster[2:]))
    await tab_reports(repo, live(SYNCED, TAB_TWO), (other, TWO), NO_ALIASES, save_disputes=True)


async def test_a_dispute_recorded_before_an_arranges_last_check_sends_nothing() -> None:
    repo = await planned_repo()
    writer = BeforeLastCheck(lambda: dispute_andersen(repo))
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), repo=repo, writer=writer)
    assert (result.kind, result.code, result.applied) == ("refused", "tab_changed", "no")
    assert writer.writes == []
    assert (await pine(repo))[OLD_KEY] == DISPUTED
    assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_a_dispute_recorded_before_the_automatic_arranges_last_check_sends_nothing() -> None:
    app = await consented()
    writer = BeforeLastCheck(lambda: dispute_andersen(app.repo))
    synced = live(SYNCED, TAB_TWO)
    result = await run(app, Sheet(synced, synced), writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "skipped", "tab_changed")
    assert result.reason == REASONS["tab_changed"]
    assert writer.writes == []
    assert (await pine(app.repo))[OLD_KEY] == DISPUTED
    assert await app.repo.all(WRITE_ATTEMPTS) == {}


async def test_a_dispute_recorded_after_an_arranges_last_check_is_not_overwritten() -> None:
    """``before_post`` is the last read before sending, so this lands after the check of
    the rows' entries; the arrange's rebind must not name player 2 again."""
    repo = await planned_repo()
    assert (await pine(repo))[OLD_KEY]["player_id"] == "2"

    async def another_check() -> None:
        await dispute_andersen(repo)

    result, writer, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=another_check
    )
    assert (result.kind, result.code) == ("written", "ordering_unverified")
    assert len(writer.writes) == 1
    assert (await pine(repo))[OLD_KEY] == DISPUTED


async def test_a_dispute_recorded_before_the_automatic_updates_last_check_sends_nothing() -> None:
    """Zed's row proved a drop in the first guard; another fresh check then finds a Zed
    Nobody on the roster."""
    app = await setup()
    zed = row_key("Zed Nobody", "C")
    joined = replace(ONE, roster=(*ONE.roster, RosterEntry(yplayer("97", "Zed Nobody"), "BN")))

    async def dispute() -> None:
        await tab_reports(app.repo, OLD, (joined, TWO), NO_ALIASES, save_disputes=True)

    writer = BeforeLastCheck(dispute)
    result = await app.run(Sheet(OLD, OLD), writer)
    assert result is not None
    assert (result.outcome, result.code) == ("skipped", "unidentified_drop")
    assert "row 10 isn't matched to a player who left your roster" in result.reason
    assert writer.writes == []
    assert (await pine(app.repo))[zed] == DISPUTED
    assert await app.repo.all(WRITE_ATTEMPTS) == {}


@pytest.mark.parametrize("seen", [None, entry("88")], ids=["it had none", "another entry"])
async def test_a_confirm_writes_nothing_once_the_rows_entry_changed(
    seen: dict[str, str] | None,
) -> None:
    repo: InMemoryRepository = await left_repo({ADA: DISPUTED})
    binding = await current_binding(repo, "Pinecone")
    with pytest.raises(LeagueSheetServiceError, match=ENTRY_CHANGED):
        await confirm_row(repo, "Pinecone", ADA, "1", binding, seen)
    assert await pine(repo) == {ADA: DISPUTED}


async def test_a_confirm_that_saw_an_entry_since_removed_writes_nothing() -> None:
    repo = await left_repo({})
    binding = await current_binding(repo, "Pinecone")
    with pytest.raises(LeagueSheetServiceError, match=ENTRY_CHANGED):
        await confirm_row(repo, "Pinecone", ADA, "1", binding, GONE)
    assert await pine(repo) == {}


async def test_two_rows_on_one_player_carry_their_entries_to_the_confirm() -> None:
    """A contested row can hold an entry; the owner's confirm needs it as seen."""
    twice = row_key("Knight, A.", "C")
    repo = await left_repo({twice: entry("1")})
    sheet = pinecone(TWO_ROWS[ADA], s.Player("Knight, A.", "C", "TBL", 1))
    report = await report_of(repo, sheet)
    m = row_of(report, twice)
    assert (m.player_id, m.left, m.stored) == (None, False, entry("1"))
    await confirm_row(repo, "Pinecone", twice, "5", report.binding, m.stored)
    assert (await pine(repo))[twice] == entry("5")
    await confirm(repo, "Pinecone", ADA, "1")
    assert (await pine(repo))[ADA] == entry("1")
