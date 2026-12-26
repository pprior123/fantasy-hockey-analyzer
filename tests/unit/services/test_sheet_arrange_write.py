"""Arranging's write, dormant (plan docs/plans/tab-order.md §0.6; TO-3c): the
read-back with the rebinds in memory and exact salaries, the rebinds'
compare-and-set, and the lost answer."""

from dataclasses import replace
from typing import Any

import pytest

from fha.domain.matcher import NO_ALIASES, Aliases
from fha.domain.sheet_arrange import Binding, Rebind
from fha.services import sheet_arrange
from fha.services.free_agents import row_key
from fha.services.league_sheet import (
    COLLECTION,
    TAB_BINDINGS,
    bind_tab,
    load_league_sheet,
    move_row_bindings,
    tab_reports,
    unsaved_tab_reports,
)
from fha.services.sheet_arrange import write_arrange
from fha.services.sheet_update import WRITE_ATTEMPTS
from fha.sources.league_sheet.models import LeagueSheetError
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.memory import InMemoryRepository
from fha.storage.repository import RepositoryConflictError, RepositoryError
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import (
    BeforeLastCheck,
    confirm,
    current_binding,
    put_rows,
    stored_rows,
)
from tests.unit.services.test_league_sheet_service import ONE, TAB_TWO, TWO, Interleaved
from tests.unit.services.test_sheet_arrange_service import LOST, SYNCED, attempt
from tests.unit.services.test_sheet_update_service import (
    BEFORE,
    Clock,
    Reads,
    bound_repo,
    live,
    snapshot,
)

OLD_KEY = row_key("Andersen", "G")  # Andersen's row, before it is tidied
NEW_KEY = row_key("Andersen, Frederik", "G")

# SYNCED as the plan writes it: C, LW, then the two G by salary; text tidied.
ARRANGED = replace(
    SYNCED,
    players=[
        s.Player("Knight, Ada", "C", "TB", 5_000_000),
        s.Player("Wall, Cy", "LW", "Bos", 1_000_000),
        s.Player("Oettinger, Jake", "G", "Dal", 8_250_000),
        s.Player("Andersen, Frederik", "G", "Car", 3_400_000),
    ],
    below=[s.IRRow("IR", s.Player("Stone, Bo", "D", "Edm", 2_000_000))],
)


def arranged(*players: s.Player, ir: s.Player | None = None) -> Any:
    """ARRANGED's sheet, with players (by row order) and the IR player replaced."""
    tab = replace(ARRANGED, players=[*players, *ARRANGED.players[len(players) :]])
    if ir is not None:
        tab = replace(tab, below=[s.IRRow("IR", ir)])
    return live(tab, TAB_TWO)


async def planned_repo(repo: InMemoryRepository | None = None) -> InMemoryRepository:
    """A bound repo after a page showed SYNCED: its automatic matches are saved
    (arranging itself saves none, plan tab-order §0.9)."""
    repo = repo or await bound_repo()
    await tab_reports(repo, live(SYNCED, TAB_TWO), (await snapshot()).teams, NO_ALIASES)
    return repo


async def arrange(
    *reads: Any,
    repo: InMemoryRepository | None = None,
    writer: FakeLeagueSheetWriter | None = None,
    before_post: Any = None,
    before_write: Any = None,
):  # type: ignore[no-untyped-def]
    repo = repo or await planned_repo()
    writer = writer or FakeLeagueSheetWriter()
    result = await write_arrange(
        repo,
        Clock(),
        Reads(*reads),
        writer,
        await snapshot(),
        by="manual",
        before_post=before_post,
        before_write=before_write,
    )
    return result, writer, repo


async def pinecone(repo: InMemoryRepository) -> dict[str, Any]:
    return dict((await stored_rows(repo)).get("Pinecone", {}))


async def stored(repo: InMemoryRepository) -> Any:
    return await repo.get(COLLECTION, TAB_BINDINGS)


# ---------------------------------------------------------------- the verified write


async def test_an_arrangement_is_written_read_back_and_its_rebinds_persisted() -> None:
    repo = await planned_repo()
    before = await pinecone(repo)
    assert before[OLD_KEY] == {"player_id": "2", "how": "auto:surname"}
    result, writer, _ = await arrange(live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo)

    assert (result.kind, result.code, result.applied) == ("written", None, "yes"), result.message
    assert (
        result.message
        == "Written: 14 cells on Pinecone. It is in order, and PAYROLL is still $17,650,000."
    )
    assert len(writer.writes) == 1
    assert result.changes == (
        "tidy Knight, Ada",
        "tidy Wall, Cy",
        "tidy Oettinger, Jake",
        "tidy Andersen, Frederik",
        "tidy Stone, Bo",
    )
    after = await pinecone(repo)
    expected = {k: v for k, v in before.items() if k != OLD_KEY}
    expected[NEW_KEY] = {"player_id": "2", "how": "auto:surname"}  # the source's how
    assert after == expected
    assert await repo.all(WRITE_ATTEMPTS) == {}  # resolved


async def test_a_rebind_with_no_stored_how_stores_the_plans_own_match() -> None:
    repo = await bound_repo()
    await confirm(repo, "Pinecone", "other|C", "1")  # untouched
    rebind = Rebind("2", OLD_KEY, NEW_KEY, None)
    conflicts = await move_row_bindings(
        repo,
        "Pinecone",
        [rebind],
        {},
        {"2": "auto:surname"},
        await current_binding(repo, "Pinecone"),
    )
    assert conflicts == ()
    assert await pinecone(repo) == {
        "other|C": {"player_id": "1", "how": "confirmed"},
        NEW_KEY: {"player_id": "2", "how": "auto:surname"},
    }


async def test_a_source_bound_meanwhile_to_another_player_is_a_conflict_and_stays() -> None:
    repo = await bound_repo()
    await confirm(repo, "Pinecone", OLD_KEY, "1")  # was unbound when planned
    rebind = Rebind("2", OLD_KEY, NEW_KEY, None)
    conflicts = await move_row_bindings(
        repo, "Pinecone", [rebind], {}, {"2": "auto:exact"}, await current_binding(repo, "Pinecone")
    )
    assert conflicts == (OLD_KEY,)
    assert await pinecone(repo) == {OLD_KEY: {"player_id": "1", "how": "confirmed"}}


# ---------------------------------------------------------------- the read-back


async def test_a_salary_that_only_rounds_to_the_written_amount_fails_the_read_back() -> None:
    repo = await planned_repo()
    before = await stored(repo)
    cents = arranged(
        ARRANGED.players[0], s.Player("Wall, Cy", "LW", "Bos", 1_000_000.4)
    )  # row 8 gets Wall's salary, which reads back $0.40 off
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), cents, repo=repo)
    assert (result.kind, result.code, result.applied) == ("unknown", "unverified", "yes")
    assert result.message == (
        "Written (14 cells), but these salaries don't hold exactly what was written: F8. "
        "Check the tab."
    )
    assert await stored(repo) == before  # no rebind persisted
    assert [d["kind"] for d in (await repo.all(WRITE_ATTEMPTS)).values()] == ["arrange"]


async def test_the_read_back_checks_cells_payroll_and_the_re_plan() -> None:
    cases = {
        # the tab still holds the old cells
        live(SYNCED, TAB_TWO): "the tab doesn't hold the cells that were written",
        # Knight's salary (not written) moved $1 to another unwritten cell: PAYROLL differs
        arranged(s.Player("Knight, Ada", "C", "TB", 5_000_001)): (
            "PAYROLL reads $17,650,001, not the unchanged $17,650,000"
        ),
        # unwritten salaries changed, PAYROLL kept: the goalies are out of order now
        arranged(
            s.Player("Knight, Ada", "C", "TB", 10_250_000),
            ARRANGED.players[1],
            s.Player("Oettinger, Jake", "G", "Dal", 3_000_000),
        ): "the tab still isn't in order",
        # the IR row's salary (not written) is no longer whole dollars
        arranged(ir=s.Player("Stone, Bo", "D", "Edm", 2_000_000.5)): (
            "it can't be checked now (row 11's salary isn't a whole-dollar number)"
        ),
    }
    for sheet, why in cases.items():
        repo = await planned_repo()
        before = await stored(repo)
        result, _, _ = await arrange(live(SYNCED, TAB_TWO), sheet, repo=repo)
        assert (result.kind, result.code) == ("unknown", "unverified"), why
        assert result.message == f"Written (14 cells), but {why}. Check the tab."
        assert await stored(repo) == before, why


async def test_a_tab_unbound_during_the_write_cannot_be_re_planned() -> None:
    repo = await planned_repo()

    async def unbind() -> None:
        await bind_tab(repo, "Pinecone", None)

    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=unbind
    )
    assert result.code == "unverified"
    assert "the tab can't be planned now (No tab is bound to your team yet" in result.message


async def test_a_read_back_that_cannot_be_read_is_unverified() -> None:
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), LeagueSheetError("HTTP 503"))
    assert (result.kind, result.code) == ("unknown", "unverified")
    assert (
        result.message
        == "Written (14 cells), but the tab couldn't be read back (HTTP 503). Check the tab."
    )


async def test_the_read_backs_matching_pass_saves_no_binding() -> None:
    # Maple's row now reads "Moss": a page load would save that automatic match.
    moss = replace(TAB_TWO, players=[TAB_TWO.players[0], s.Player("Moss", "D", "SEA", 2_000_000)])
    repo = await planned_repo()
    maple = (await stored_rows(repo))["Maple"]
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), live(ARRANGED, moss), repo=repo)
    assert result.kind == "written", result.message
    assert (await stored_rows(repo))["Maple"] == maple
    assert row_key("Moss", "D") not in maple


async def test_unsaved_reports_match_with_the_given_bindings_and_save_nothing() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    before = await stored(repo)
    snap = await snapshot()
    sheet = live(ARRANGED, TAB_TWO)
    # A binding given in memory is used as stored: Wall's row keeps its given "how".
    reports = await unsaved_tab_reports(
        repo,
        sheet,
        snap.teams,
        Aliases(),
        tab="Pinecone",
        rows={row_key("Wall, Cy", "LW"): Binding("5", "x")},
    )
    rows = {m.row.name: (m.player_id, m.how) for m in reports[0].rows}
    assert rows["Wall, Cy"] == ("5", "x")
    assert rows["Andersen, Frederik"] == ("2", "auto:normalized")
    assert {m.row.name: m.player_id for m in reports[1].rows} == {
        "Dee Hill": "11",
        "Moss, Eve": "12",
    }
    assert await stored(repo) == before


# ---------------------------------------------------------------- the rebinds' compare-and-set


async def test_an_admin_confirm_during_the_write_stands_and_ordering_is_unverified() -> None:
    for key in (NEW_KEY, OLD_KEY):  # the destination, then the source, for another player
        repo = await planned_repo()

        async def admin_confirm(repo: Any = repo, key: str = key) -> None:
            await confirm(repo, "Pinecone", key, "1")

        result, writer, _ = await arrange(
            live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=admin_confirm
        )
        assert (result.kind, result.code, result.applied) == (
            "written",
            "ordering_unverified",
            "yes",
        )
        assert result.message == (
            "Written: 14 cells on Pinecone, but the ordering isn't verified: a row's binding "
            "changed during the write, and that change stands. Open Tidy my tab again."
        )
        assert len(writer.writes) == 1
        bound = await pinecone(repo)
        assert bound[key] == {"player_id": "1", "how": "confirmed"}  # the owner's confirm
        if key == OLD_KEY:
            assert NEW_KEY not in bound  # all or nothing
        assert await repo.all(WRITE_ATTEMPTS) == {}  # written: resolved


async def test_a_confirm_between_the_rebinds_read_and_write_is_re_checked() -> None:
    repo = Interleaved("write")
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    repo = await planned_repo(repo)

    async def arm() -> None:  # after the plan: the next bindings write is the rebinds'
        async def admin_confirm() -> None:
            await confirm(repo, "Pinecone", NEW_KEY, "1")

        repo.between = admin_confirm

    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=arm
    )
    assert result.code == "ordering_unverified", result.message
    assert (await pinecone(repo))[NEW_KEY] == {"player_id": "1", "how": "confirmed"}


async def test_a_source_confirmed_for_the_same_player_meanwhile_carries_confirmed() -> None:
    repo = await planned_repo()

    async def admin_confirm() -> None:
        await confirm(repo, "Pinecone", OLD_KEY, "2")

    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=admin_confirm
    )
    assert (result.kind, result.code) == ("written", None), result.message
    bound = await pinecone(repo)
    assert OLD_KEY not in bound
    assert bound[NEW_KEY] == {"player_id": "2", "how": "confirmed"}


@pytest.mark.parametrize("key", [OLD_KEY, NEW_KEY], ids=["source", "destination"])
@pytest.mark.parametrize("player_id", ["2", "1"], ids=["the same player", "another"])
async def test_the_last_check_judges_a_confirm_by_the_rebinds_own_rule(
    key: str, player_id: str
) -> None:
    repo = await planned_repo()
    writer = BeforeLastCheck(lambda: confirm(repo, "Pinecone", key, player_id))
    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, writer=writer
    )
    confirmed = {"player_id": player_id, "how": "confirmed"}
    bound = await pinecone(repo)
    if player_id == "2":
        assert (result.kind, result.code) == ("written", None), result.message
        assert OLD_KEY not in bound
        assert bound[NEW_KEY] == confirmed
    else:
        assert (result.kind, result.code) == ("refused", "tab_changed")
        assert writer.writes == []
        assert bound[key] == confirmed


async def test_a_tab_rebound_before_the_last_check_sends_nothing() -> None:
    repo = await planned_repo()
    before = await pinecone(repo)

    async def rebind() -> None:  # to the same team, with the same rows: only tab_rev differs
        await bind_tab(repo, "Pinecone", None)
        await bind_tab(repo, "Pinecone", ONE.team_key)
        await tab_reports(repo, live(SYNCED, TAB_TWO), (await snapshot()).teams, NO_ALIASES)
        assert await pinecone(repo) == before

    writer = BeforeLastCheck(rebind)
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), repo=repo, writer=writer)
    assert (result.kind, result.code) == ("refused", "tab_changed")
    assert writer.writes == []


async def test_storage_failing_in_the_last_check_sends_nothing(monkeypatch: Any) -> None:
    repo = await planned_repo()
    real = repo.get

    async def get(collection: str, doc_id: str) -> Any:
        if doc_id == TAB_BINDINGS:
            raise RepositoryError("project fha-prod refused", detail="HTTP 503")
        return await real(collection, doc_id)

    async def fail() -> None:
        monkeypatch.setattr(repo, "get", get)

    writer = BeforeLastCheck(fail)
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), repo=repo, writer=writer)
    assert (result.kind, result.code) == ("unreadable", "storage_failed")
    assert writer.writes == []


async def test_a_destination_confirmed_for_the_same_player_keeps_confirmed() -> None:
    repo = await planned_repo()

    async def admin_confirm() -> None:
        await confirm(repo, "Pinecone", NEW_KEY, "2")

    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=admin_confirm
    )
    assert (result.kind, result.code) == ("written", None), result.message
    bound = await pinecone(repo)
    assert OLD_KEY not in bound
    assert bound[NEW_KEY] == {"player_id": "2", "how": "confirmed"}


async def test_rebinds_that_keep_conflicting_end_written_but_unverified(monkeypatch: Any) -> None:
    async def conflicting(*args: Any, **kwargs: Any) -> Any:
        raise RepositoryConflictError("league_sheet/row_bindings kept changing: gave up after 4")

    monkeypatch.setattr(sheet_arrange, "move_row_bindings", conflicting)
    result, _, _ = await arrange(live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO))
    assert (result.kind, result.code, result.applied) == ("unknown", "unverified", "yes")
    assert "the app's storage failed afterwards" in result.message


# ---------------------------------------------------------------- the lost answer


async def test_a_lost_answer_with_every_new_cell_goes_on_to_the_read_back_and_rebinds() -> None:
    repo = await planned_repo()
    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO),
        live(ARRANGED, TAB_TWO),  # read once, for both the check and the read-back
        repo=repo,
        writer=FakeLeagueSheetWriter(LOST),
    )
    assert (result.kind, result.code) == ("written", None), result.message
    assert result.message.startswith("Google's answer was lost, but the write went through. ")
    bound = await pinecone(repo)
    assert OLD_KEY not in bound
    assert bound[NEW_KEY]["player_id"] == "2"


async def test_a_lost_answer_with_old_mixed_or_unknown_cells_persists_no_rebind() -> None:
    half = replace(ARRANGED, players=[*ARRANGED.players[:2], *SYNCED.players[2:]])
    for after in (live(SYNCED, TAB_TWO), live(half, TAB_TWO), live(TAB_TWO)):
        repo = await planned_repo()
        before = await stored(repo)
        result, _, _ = await arrange(
            live(SYNCED, TAB_TWO), after, repo=repo, writer=FakeLeagueSheetWriter(LOST)
        )
        assert (result.kind, result.code, result.applied) == ("unknown", "lost_answer", "maybe")
        assert await stored(repo) == before
        assert [d["kind"] for d in (await repo.all(WRITE_ATTEMPTS)).values()] == ["arrange"]


async def test_a_lost_answer_is_checked_on_exact_salaries() -> None:
    # every new cell is there but row 8's salary, which reads $0.25 off: not "went through"
    repo = await planned_repo()
    before = await stored(repo)
    cents = arranged(ARRANGED.players[0], s.Player("Wall, Cy", "LW", "Bos", 1_000_000.25))
    result, _, _ = await arrange(
        live(SYNCED, TAB_TWO), cents, repo=repo, writer=FakeLeagueSheetWriter(LOST)
    )
    assert (result.kind, result.code, result.applied) == ("unknown", "lost_answer", "maybe")
    assert "went through" not in result.message
    assert await stored(repo) == before  # no rebind persisted
    assert [d["kind"] for d in (await repo.all(WRITE_ATTEMPTS)).values()] == ["arrange"]


# ---------------------------------------------------------------- before the write


async def test_nothing_is_written_when_there_is_nothing_to_arrange_or_it_is_refused() -> None:
    sheet_error = LeagueSheetError("HTTP 503")
    cases: list[tuple[Any, Any, str, str | None]] = [
        (await bound_repo(), live(ARRANGED, TAB_TWO), "up_to_date", None),
        (await bound_repo(), BEFORE, "refused", "refusal"),
        (InMemoryRepository(), live(SYNCED, TAB_TWO), "refused", "problem_unbound"),
        (await bound_repo(), sheet_error, "unreadable", "sheet_unreadable"),
        (
            await bound_repo(),
            live(SYNCED, TAB_TWO, editable=("Pinecone", "Maple")),
            "refused",
            "others_unprotected",
        ),
    ]
    for repo, sheet, kind, code in cases:
        result, writer, _ = await arrange(sheet, repo=repo)
        assert (result.kind, result.code) == (kind, code), result.message
        assert writer.writes == []
        assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_the_callers_check_sees_the_plan_and_can_refuse() -> None:
    seen: list[Any] = []

    async def stale(update: Any) -> str | None:
        seen.append(update)
        return "tab_changed"

    result, writer, _ = await arrange(live(SYNCED, TAB_TWO), before_write=stale)
    assert (result.kind, result.code) == ("refused", "tab_changed")
    assert writer.writes == []
    assert seen[0].plan.rebinds[0].new_key == NEW_KEY


async def test_an_unresolved_attempt_of_either_kind_blocks_an_arrangement() -> None:
    for kind in ("sync", "arrange"):
        repo = await planned_repo()
        await repo.put(WRITE_ATTEMPTS, "x", attempt(kind))  # type: ignore[arg-type]
        result, writer, _ = await arrange(live(SYNCED, TAB_TWO), repo=repo)
        assert (result.kind, result.code) == ("refused", "earlier_unknown")
        assert writer.writes == []


async def test_storage_failing_before_the_write_sends_nothing(monkeypatch: Any) -> None:
    async def failing(*args: Any) -> Any:
        raise RepositoryError("project fha-prod refused", detail="HTTP 503")

    result, writer, _ = await arrange(live(SYNCED, TAB_TWO), before_write=failing)
    assert (result.kind, result.code) == ("unreadable", "storage_failed")
    monkeypatch.setattr(sheet_arrange, "load_bindings", failing)
    again, _, _ = await arrange(live(SYNCED, TAB_TWO), repo=await bound_repo())
    assert (again.kind, again.code) == ("unreadable", "storage_failed")
    assert writer.writes == []


async def test_a_caller_check_that_passes_lets_the_write_go_on() -> None:
    async def fine(update: Any) -> str | None:
        return None

    result, writer, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), before_write=fine
    )
    assert result.kind == "written", result.message
    assert len(writer.writes) == 1


async def test_no_rebinds_write_nothing() -> None:
    repo = await bound_repo()
    binding = await current_binding(repo, "Pinecone")
    before = await stored(repo)
    assert await move_row_bindings(repo, "Pinecone", [], {}, {}, binding) == ()
    assert await stored(repo) == before


async def test_every_final_key_is_checked_and_a_changed_binding_with_none_still_conflicts() -> None:
    """TO-F2b: a final key may hold the snapshot's entry, the entry its rebind
    stores, or the planned player ``confirmed``; anything else conflicts. With no
    rebinds and no final keys, a changed binding still conflicts (on the tab)."""
    repo = await bound_repo()
    binding = await current_binding(repo, "Pinecone")
    auto = {"player_id": "2", "how": "auto:exact"}
    await put_rows(repo, {"Pinecone": {OLD_KEY: auto, NEW_KEY: auto, "c|C": auto}})
    seen = {OLD_KEY: Binding("2", "auto:exact")}
    rebind = Rebind("2", OLD_KEY, NEW_KEY, "auto:exact")
    finals = {NEW_KEY: "2", "c|C": "2"}  # c|C: not the snapshot's, no rebind's, not confirmed
    conflicts = await move_row_bindings(
        repo, "Pinecone", [rebind], seen, {}, binding, finals=finals
    )
    assert conflicts == ("c|C",)
    finals = {NEW_KEY: "2"}  # NEW_KEY already holds what the rebind stores
    assert (
        await move_row_bindings(repo, "Pinecone", [rebind], seen, {}, binding, finals=finals) == ()
    )
    assert await pinecone(repo) == {NEW_KEY: auto, "c|C": auto}
    await bind_tab(repo, "Pinecone", None)
    await bind_tab(repo, "Pinecone", ONE.team_key)
    assert await move_row_bindings(repo, "Pinecone", [], {}, {}, binding) == ("Pinecone",)


def test_the_in_memory_rebinds_leave_another_players_source_alone() -> None:
    stale = {OLD_KEY: Binding("9", "auto:exact"), "x|C": Binding("1", "confirmed")}
    moved = sheet_arrange._rebound(stale, [Rebind("2", OLD_KEY, NEW_KEY, None)], {"2": "auto:y"})
    assert moved == {**stale, NEW_KEY: Binding("2", "auto:y")}


async def test_one_conflicting_rebind_stops_them_all() -> None:
    repo = await bound_repo()
    await confirm(repo, "Pinecone", "b new|C", "7")  # another player took b's destination
    rebinds = [
        Rebind("2", "a old|G", "a new|G", "auto:exact"),
        Rebind("3", "b old|C", "b new|C", None),
    ]
    conflicts = await move_row_bindings(
        repo, "Pinecone", rebinds, {}, {"3": "auto:exact"}, await current_binding(repo, "Pinecone")
    )
    assert conflicts == ("b new|C",)
    assert await pinecone(repo) == {"b new|C": {"player_id": "7", "how": "confirmed"}}


async def test_a_tab_rebound_during_the_write_leaves_the_rebinds_unpersisted() -> None:
    """TO-F2a: the rebinds carry the arrange snapshot's binding. With no consent
    check (``before_rebind``), a rebind of the tab to the same team during the
    write still stops them: "ordering unverified"."""
    repo = await planned_repo()

    before = await pinecone(repo)

    async def rebind() -> None:
        await bind_tab(repo, "Pinecone", None)
        await bind_tab(repo, "Pinecone", ONE.team_key)
        # a page load re-saves the same matches under the new binding, so only the
        # binding, not a row, differs from the arrange's snapshot
        stored = await load_league_sheet(repo)
        assert stored is not None
        await tab_reports(repo, stored[0], (await snapshot()).teams, Aliases())
        assert await pinecone(repo) == before

    result, writer, _ = await arrange(
        live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo, before_post=rebind
    )
    assert (result.kind, result.code) == ("written", "ordering_unverified"), result.message
    assert len(writer.writes) == 1
    assert await pinecone(repo) == before  # no rebind persisted
