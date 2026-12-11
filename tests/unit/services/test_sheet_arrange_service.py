"""Arranging's write plumbing, dormant (plan docs/plans/tab-order.md §0.3, §0.6; TO-3b):
``prepare_arrange``, the attempt kinds and their refusals, and the value-only check
after a lost answer."""

from dataclasses import replace
from typing import Any

from fha.domain.sheet_arrange import Binding
from fha.services import sheet_arrange
from fha.services.free_agents import row_key, set_aav_override
from fha.services.league_sheet import COLLECTION, TAB_BINDINGS, TabBinding, bind_tab
from fha.services.sheet_arrange import ARRANGE_ENABLED, prepare_arrange
from fha.services.sheet_update import (
    ATTEMPT_SECONDS,
    BLOCKED,
    WRITE_ATTEMPTS,
    AttemptKind,
    WriteJournal,
    _landed,
    attempt_blocker,
    attempt_kind,
    prepare_update,
    write_update,
)
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter, UncertainWriteError
from fha.sources.yahoo.models import RosterEntry
from fha.storage.memory import InMemoryRepository
from fha.storage.repository import RepositoryError
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import AfterClaim, confirm, stored_rows
from tests.unit.services.test_league_sheet_service import ONE, TAB_TWO, ReadOrder, yplayer
from tests.unit.services.test_sheet_update_service import (
    AFTER,
    AFTER_ONE,
    BEFORE,
    RESIDUE,
    TAB_ONE,
    TWO,
    Clock,
    Reads,
    bound_repo,
    live,
    snapshot,
)

NOW = Clock().now()
OPEN = NOW + ATTEMPT_SECONDS  # an attempt recorded just now: unresolved
LOST = UncertainWriteError("Sheets API write: no answer (ReadTimeout)")

# ONE's roster, in sync with Yahoo but out of order (G before LW), text untidied.
SYNCED = s.TeamTab(
    "Pinecone",
    [
        s.Player("Ada Knight", "C", "TBL", 5_000_000),
        s.Player("Andersen", "G", "CAR", 3_400_000),
        s.Player("Jake Oettinger", "G", "DAL", 8_250_000),
        s.Player("Cy Wall", "LW", "BOS", 1_000_000),
    ],
    below=[s.IRRow("IR", s.Player("Bo Stone", "D", "EDM", 2_000_000))],
)


def test_arranging_is_on() -> None:
    assert ARRANGE_ENABLED is True  # TO-6: the owner's answer (§0.1); tests of "off" patch it


# ---------------------------------------------------------------- prepare_arrange


async def test_prepare_arrange_hands_the_planner_exactly_the_sync_result(
    monkeypatch: Any,
) -> None:
    repo = await bound_repo()
    await confirm(repo, "Pinecone", row_key("Jake Oettinger", "G"), "3")
    seen: dict[str, Any] = {}
    real = sheet_arrange.plan_arrange

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen["args"], seen["kwargs"] = args, kwargs
        seen["plan"] = real(*args, **kwargs)
        return seen["plan"]

    monkeypatch.setattr(sheet_arrange, "plan_arrange", spy)
    source = Reads(live(SYNCED, TAB_TWO))
    got = await prepare_arrange(repo, Clock(), source, await snapshot())

    assert source.sheets == []  # one fresh read
    sync = got.sync
    assert sync.plan is not None
    assert (sync.plan.changes, sync.plan.refusals, sync.ticked) == ((), (), ())
    rows, layout, roster, bindings = seen["args"]
    assert rows is sync.rows
    assert layout is sync.layout
    assert roster is sync.members
    assert [m.player_id for m in roster] == ["1", "2", "3", "4", "5"]
    assert seen["kwargs"]["sync"] is sync.plan
    assert seen["kwargs"]["salary_exact"] == {
        7: 5_000_000,
        8: 3_400_000,
        9: 8_250_000,
        10: 1_000_000,
        11: 2_000_000,
    }
    # The one snapshot's bindings with their how; this match saved nothing (§0.9, F2).
    assert bindings == {row_key("Jake Oettinger", "G"): Binding("3", "confirmed")}
    assert got.bindings == bindings
    assert (await stored_rows(repo))["Pinecone"] == {
        row_key("Jake Oettinger", "G"): {"player_id": "3", "how": "confirmed"}
    }
    assert got.plan is seen["plan"]
    assert (got.problem, got.plan.refusals) == (None, ())
    moved = [(c.name, c.from_row, c.to_row) for c in got.plan.changes if c.from_row != c.to_row]
    assert moved == [("Wall, Cy", 10, 8), ("Andersen, Frederik", 8, 10)]
    assert [(b.player_id, b.old_key, b.new_key) for b in got.plan.rebinds] == [
        ("2", "andersen|G", "frederik andersen|G")
    ]
    assert got.hows == {
        "1": "auto:exact",
        "2": "auto:surname",
        "3": "confirmed",
        "4": "auto:exact",
        "5": "auto:exact",
    }


async def test_prepare_arrange_reads_the_bindings_once_and_saves_nothing() -> None:
    """F2 probe 1 (plan tab-order §0.9): the sync verdict's matching, the planner and
    the rebinds' expectations all come from one read of the bindings document."""
    repo = ReadOrder()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    before = await repo.get(COLLECTION, TAB_BINDINGS)
    repo.gets.clear()
    got = await prepare_arrange(repo, Clock(), Reads(live(SYNCED, TAB_TWO)), await snapshot())
    assert repo.gets.count(TAB_BINDINGS) == 1
    assert await repo.get(COLLECTION, TAB_BINDINGS) == before  # no automatic match saved
    assert got.sync.binding == TabBinding(ONE.team_key, 1)
    assert got.bindings == {}
    assert got.finals == {
        "ada knight|F": "1",
        "frederik andersen|G": "2",  # his rebind's key
        "jake oettinger|G": "3",
        "cy wall|F": "5",
        "bo stone|D": "4",
    }


async def test_prepare_arrange_checks_the_fresh_reads_exact_salaries() -> None:
    cents = replace(
        SYNCED, players=[s.Player("Ada Knight", "C", "TBL", 5_000_000.4), *SYNCED.players[1:]]
    )
    got = await prepare_arrange(
        await bound_repo(), Clock(), Reads(live(cents, TAB_TWO)), await snapshot()
    )
    assert got.sync.plan is not None
    assert got.sync.plan.ok  # sync reads it rounded
    assert got.plan is not None
    assert got.plan.refusals == ("row 7's salary isn't a whole-dollar number",)


async def test_a_matched_player_with_no_yahoo_name_refuses() -> None:
    repo = await bound_repo()
    await confirm(repo, "Pinecone", row_key("Cy Wall", "LW"), "5")
    nameless = yplayer("5", "", "Bos", "LW")
    team = replace(ONE, roster=(*ONE.roster[:4], RosterEntry(nameless, "LW")))
    got = await prepare_arrange(
        repo, Clock(), Reads(live(SYNCED, TAB_TWO)), await snapshot((team, TWO))
    )
    assert got.plan is not None
    assert got.plan.refusals == ("5's name is missing from Yahoo",)
    assert (got.plan.edits, got.plan.rebinds) == ((), ())


async def test_prepare_arrange_stops_at_the_sync_problem() -> None:
    got = await prepare_arrange(
        InMemoryRepository(), Clock(), Reads(live(SYNCED, TAB_TWO)), await snapshot()
    )
    assert got.plan is None
    assert (got.problem_code, got.problem) == (
        "problem_unbound",
        "No tab is bound to your team yet (Admin, Tabs and Yahoo teams).",
    )


async def test_an_out_of_sync_tab_refuses_with_update_first() -> None:
    got = await prepare_arrange(await bound_repo(), Clock(), Reads(BEFORE), await snapshot())
    assert got.plan is not None
    assert "Update your tab first" in got.plan.refusals


# ---------------------------------------------------------------- attempt kinds


def attempt(kind: AttemptKind | None = None, deadline: float = OPEN) -> dict[str, Any]:
    doc: dict[str, Any] = {"at": NOW, "deadline": deadline, "source": "manual", "cells": 4}
    return doc if kind is None else {**doc, "kind": kind}


def test_a_record_without_a_kind_reads_as_a_roster_sync() -> None:
    assert attempt_kind(attempt()) == "sync"
    assert attempt_kind(attempt("arrange")) == "arrange"
    assert attempt_blocker("sync", {"old": attempt()}, NOW) is None
    assert attempt_blocker("arrange", {"old": attempt()}, NOW) == "earlier_unknown"


def test_which_unresolved_attempts_block_which_kind() -> None:
    sync, arrange, done = attempt("sync"), attempt("arrange"), attempt("arrange", deadline=NOW)
    assert attempt_blocker("sync", {"a": sync}, NOW) is None  # the preview warns instead
    assert attempt_blocker("sync", {"a": arrange}, NOW) == "arrange_unconfirmed"
    assert attempt_blocker("sync", {"a": done}, NOW) is None  # past its deadline
    assert attempt_blocker("arrange", {"a": sync}, NOW) == "earlier_unknown"
    assert attempt_blocker("arrange", {"a": arrange}, NOW) == "earlier_unknown"
    assert attempt_blocker("arrange", {"a": done}, NOW) is None
    assert attempt_blocker("arrange", {"me": arrange}, NOW, exclude="me") is None
    assert attempt_blocker("sync", {"me": arrange}, NOW, exclude="me") is None


async def test_the_journal_records_its_kind() -> None:
    repo = InMemoryRepository()
    await WriteJournal(repo, "auto").record("s", NOW, 3)
    await WriteJournal(repo, "manual", "arrange").record("a", NOW, 5)
    stored = await repo.all(WRITE_ATTEMPTS)
    assert {k: (d["kind"], d["source"], d["cells"]) for k, d in stored.items()} == {
        "s": ("sync", "auto", 3),
        "a": ("arrange", "manual", 5),
    }


async def journaled(
    *reads: Any,
    kind: AttemptKind = "sync",
    attempts: dict[str, dict[str, Any]] | None = None,
    before_post: Any = None,
    repo: InMemoryRepository | None = None,
):  # type: ignore[no-untyped-def]
    """A manual write of the sync plan (row 9 ticked), journaled as ``kind``."""
    repo = repo or await bound_repo()
    await set_aav_override(repo, "3", 8_000_000)
    for attempt_id, doc in (attempts or {}).items():
        await repo.put(WRITE_ATTEMPTS, attempt_id, doc)
    snap = await snapshot()
    digest = (await prepare_update(repo, snap, reads[0], (9,))).digest
    writer = FakeLeagueSheetWriter()
    result = await write_update(
        repo,
        Clock(),
        Reads(*reads),
        writer,
        snap,
        digest,
        (9,),
        journal=WriteJournal(repo, "manual", kind),
        before_post=before_post,
    )
    return result, writer, repo


async def test_a_manual_sync_is_refused_while_an_ordering_write_is_unresolved() -> None:
    result, writer, repo = await journaled(BEFORE, attempts={"x": attempt("arrange")})
    assert (result.kind, result.code, result.attempt_id) == ("refused", "arrange_unconfirmed", None)
    assert result.message == "Nothing was written: an ordering write isn't confirmed yet."
    assert writer.writes == []
    assert set(await repo.all(WRITE_ATTEMPTS)) == {"x"}  # no attempt of its own opened


async def test_a_manual_sync_still_writes_past_a_sync_attempt_or_an_expired_one() -> None:
    for attempts in (
        {"x": attempt("sync")},
        {"x": attempt()},  # an old record, no kind
        {"x": attempt("arrange", deadline=NOW)},
    ):
        result, writer, repo = await journaled(BEFORE, AFTER, attempts=attempts)
        assert result.kind == "written", (attempts, result.message)
        assert len(writer.writes) == 1
        assert set(await repo.all(WRITE_ATTEMPTS)) == {"x"}


async def test_the_last_check_before_sending_sees_an_attempt_recorded_meanwhile() -> None:
    cases: tuple[tuple[AttemptKind, AttemptKind, str], ...] = (
        ("sync", "arrange", "arrange_unconfirmed"),
        ("arrange", "sync", "earlier_unknown"),
    )
    for kind, other, code in cases:
        repo = AfterClaim()  # recorded after this write's claim, before its last check
        await bind_tab(repo, "Pinecone", ONE.team_key)
        await bind_tab(repo, "Maple", TWO.team_key)

        async def competing(repo: Any = repo, other: AttemptKind = other) -> None:
            await repo.put(WRITE_ATTEMPTS, "other", attempt(other))

        repo.hook = competing
        result, writer, _ = await journaled(BEFORE, AFTER, kind=kind, repo=repo)
        assert repo.hook is None  # it ran
        assert (result.kind, result.code) == ("refused", code), result.message
        assert result.message == f"Nothing was written: {BLOCKED[code]}."
        assert writer.writes == []
        assert set(await repo.all(WRITE_ATTEMPTS)) == {"other"}  # its own was cleared


async def test_the_last_check_excludes_the_attempt_just_recorded() -> None:
    # An ordering write is blocked by any unresolved attempt, but not by its own.
    result, writer, repo = await journaled(BEFORE, AFTER, kind="arrange")
    assert result.kind == "written", result.message
    assert len(writer.writes) == 1
    assert await repo.all(WRITE_ATTEMPTS) == {}


# ---------------------------------------------------------------- the value-only check


async def sync_edits() -> Any:
    repo = await bound_repo()
    await set_aav_override(repo, "3", 8_000_000)
    update = await prepare_update(repo, await snapshot(), BEFORE, (9,))
    assert update.plan is not None
    assert update.tab is not None
    return update.tab, update.plan.edits


async def test_the_value_only_check_reads_new_old_mixed_and_unknown_cells() -> None:
    tab, edits = await sync_edits()
    half = replace(AFTER_ONE, players=[*AFTER_ONE.players[:3], *TAB_ONE.players[3:]])
    assert _landed(AFTER, tab, edits) is True
    assert _landed(BEFORE, tab, edits) is False
    assert _landed(live(half, TAB_TWO), tab, edits) is None  # mixed
    assert _landed(live(RESIDUE, TAB_TWO), tab, edits) is None  # a skipped row: unknown
    assert _landed(live(TAB_TWO), tab, edits) is None  # the tab is gone
    assert (
        _landed(replace(AFTER, tabs=tuple(replace(t, sheet_id=99) for t in AFTER.tabs)), tab, edits)
        is None
    )  # recreated
    broken = live(replace(AFTER_ONE, payroll_formula="=F7+F8"), TAB_TWO)
    assert _landed(broken, tab, edits) is None  # unreadable


async def test_a_lost_answer_is_checked_without_matching_or_binding() -> None:
    # Row 9 holds the written name, row 10 the old one: a fresh match would bind row 9.
    half = replace(AFTER_ONE, players=[*AFTER_ONE.players[:3], *TAB_ONE.players[3:]])
    repo = await bound_repo()
    await set_aav_override(repo, "3", 8_000_000)
    snap = await snapshot()
    digest = (await prepare_update(repo, snap, BEFORE, (9,))).digest
    before = await repo.get(COLLECTION, TAB_BINDINGS)
    result = await write_update(
        repo,
        Clock(),
        Reads(BEFORE, live(half, TAB_TWO)),
        FakeLeagueSheetWriter(LOST),
        snap,
        digest,
        (9,),
    )
    assert (result.kind, result.code) == ("unknown", "lost_answer")
    assert await repo.get(COLLECTION, TAB_BINDINGS) == before


class FailingAll(InMemoryRepository):
    """Listing the attempts fails on the ``fail_on``-th call (1-based)."""

    def __init__(self, fail_on: int) -> None:
        super().__init__()
        self.calls, self.fail_on = 0, fail_on

    async def all(self, collection: str) -> Any:
        if collection == WRITE_ATTEMPTS:
            self.calls += 1
            if self.calls == self.fail_on:
                raise RepositoryError("project fha-prod refused", detail="HTTP 503")
        return await super().all(collection)


async def test_attempts_that_cannot_be_listed_send_nothing() -> None:
    for fail_on in (1, 2):  # before recording, then the last check before sending
        repo = FailingAll(fail_on)
        await bind_tab(repo, "Pinecone", ONE.team_key)
        await bind_tab(repo, "Maple", TWO.team_key)
        result, writer, _ = await journaled(BEFORE, AFTER, repo=repo)
        assert (result.kind, result.code) == ("unreadable", "storage_failed"), fail_on
        assert writer.writes == []
        assert await InMemoryRepository.all(repo, WRITE_ATTEMPTS) == {}  # cleared, or never opened


async def test_the_value_only_check_reads_an_arrange_plans_cells() -> None:
    # A blank row inside the range: Cy Wall fills it, and the last player row is cleared.
    spaced = replace(SYNCED, players=[SYNCED.players[0], None, *SYNCED.players[1:]])
    got = await prepare_arrange(
        await bound_repo(), Clock(), Reads(live(spaced, TAB_TWO)), await snapshot()
    )
    assert got.plan is not None
    assert got.sync.tab is not None
    tab, edits = got.sync.tab, got.plan.edits
    cleared = {(e.row, e.column) for e in edits if e.new is None}
    assert cleared == {(11, "C"), (11, "D"), (11, "E"), (11, "F")}
    arranged = replace(
        spaced,
        players=[
            s.Player("Knight, Ada", "C", "TB", 5_000_000),
            s.Player("Wall, Cy", "LW", "Bos", 1_000_000),
            s.Player("Oettinger, Jake", "G", "Dal", 8_250_000),
            s.Player("Andersen, Frederik", "G", "Car", 3_400_000),
            None,
        ],
        below=[s.IRRow("IR", s.Player("Stone, Bo", "D", "Edm", 2_000_000))],
    )
    half = replace(arranged, players=[*arranged.players[:2], *spaced.players[2:]])
    assert _landed(live(arranged, TAB_TWO), tab, edits) is True
    assert _landed(live(spaced, TAB_TWO), tab, edits) is False
    assert _landed(live(half, TAB_TWO), tab, edits) is None
