"""The automatic arrange (plan docs/plans/tab-order.md §0.7; TO-5): with consent
to keep the tab in order, a check that roster sync has nothing to write for
reads fresh and arranges the tab in the same check, journaled as an automatic
``arrange``; synthetic sheets only."""

import asyncio
import time
from dataclasses import asdict, replace
from typing import Any

import pytest

from fha.services import sheet_arrange
from fha.services.documents import update_document
from fha.services.free_agents import row_key
from fha.services.league_sheet import (
    COLLECTION,
    TAB_BINDINGS,
    bind_tab,
    read_league_sheet,
    tab_rev,
)
from fha.services.sheet_auto import REASONS, AutoUpdate, auto_update, log_entries, set_enabled
from fha.services.sheet_tidy import (
    CONSENT,
    Identity,
    consent_holds,
    spreadsheet_hash,
    withdraw_consent,
)
from fha.services.sheet_update import (
    GENERATION,
    WRITE_ATTEMPTS,
    WriteJournal,
    prepare_update,
)
from fha.sources.league_sheet.models import ParsedSheet
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.repository import RepositoryError
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import confirm
from tests.unit.services.test_league_sheet_service import ONE, TAB_TWO, TWO
from tests.unit.services.test_sheet_arrange_service import SYNCED
from tests.unit.services.test_sheet_arrange_write import ARRANGED
from tests.unit.services.test_sheet_auto import Setup, Sheet, setup
from tests.unit.services.test_sheet_update_service import live

SHEET = "spreadsheet-a"  # the configured LEAGUE_SHEET_ID, in these tests
BEFORE = live(SYNCED, TAB_TWO)  # in sync with the roster, out of order
IN_ORDER = live(ARRANGED, TAB_TWO)  # BEFORE as the arrange writes it
MOVED = 2  # Andersen (row 2 to 4) and Wall (row 4 to 2); Knight and Oettinger are tidied in place


@pytest.fixture(autouse=True)
def arranging_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", True)


async def consented(stored: ParsedSheet = BEFORE, **kwargs: Any) -> Setup:
    """The automatic set-up, with consent stored for Pinecone in ``stored``."""
    app = await setup(stored, **{"bindings": {}, **kwargs})
    tab = stored.tab("Pinecone")
    assert tab is not None
    assert tab.sheet_id is not None

    def add(doc: dict[str, Any] | None) -> dict[str, Any]:
        doc = doc or {}
        identity = Identity(
            spreadsheet_hash(SHEET),
            "Pinecone",
            tab.sheet_id,
            ONE.team_key,
            tab_rev(doc, "Pinecone"),
        )
        return {**doc, CONSENT: {**asdict(identity), "since": app.clock.now()}}

    await update_document(app.repo, COLLECTION, TAB_BINDINGS, add)
    assert await consent_holds(app.repo, SHEET, stored, "Pinecone", ONE.team_key)
    return app


async def run(
    app: Setup, sheet: Sheet, writer: Any, spreadsheet_id: str | None = SHEET
) -> AutoUpdate | None:
    return await auto_update(
        app.repo,
        app.clock,
        app.refresh,
        sheet,
        writer,
        fetched_at=app.clock.now(),
        started=time.monotonic(),
        spreadsheet_id=spreadsheet_id,
    )


async def next_check(app: Setup) -> None:
    """A newer saved generation: the next automatic check."""
    app.clock.t += 60
    await app.save_generation()


def players(tab: s.TeamTab, *rows: s.Player | None) -> ParsedSheet:
    return live(replace(tab, players=list(rows)), TAB_TWO)


# ---------------------------------------------------------------- the arrange


async def test_a_tab_in_sync_is_read_fresh_arranged_and_logged() -> None:
    app = await consented()
    sheet, writer = Sheet(BEFORE, BEFORE, IN_ORDER), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code, result.reason) == (
        "arrange",
        "written",
        None,
        "",
    )
    assert result.source == "auto"
    assert result.moved == MOVED
    assert len(writer.writes) == 1
    assert writer.writes[0][0] == "Pinecone"
    assert result.cells == len(writer.writes[0][1])
    assert sheet.calls == 3  # the check's fresh read, the arrange's own, the read-back
    assert await app.repo.all(WRITE_ATTEMPTS) == {}
    assert await log_entries(app.repo) == [result]
    # the next check finds it in order: one read for sync, one for the arrange, nothing written
    await next_check(app)
    again = Sheet(IN_ORDER, IN_ORDER)
    assert await run(app, again, writer) is None
    assert again.calls == 2
    assert len(writer.writes) == 1


async def test_the_arrange_takes_part_in_the_write_generation() -> None:
    app = await consented()
    await run(app, Sheet(BEFORE, BEFORE, IN_ORDER), FakeLeagueSheetWriter())
    generation = await app.repo.get(COLLECTION, GENERATION)
    assert generation == {"gen": 2}  # claimed, then released


async def test_a_roster_change_syncs_first_and_the_arrange_comes_at_the_next_check() -> None:
    gone = s.Player("Zed Nobody", "C", "TOR", 1_000_000)
    stale = players(SYNCED, *SYNCED.players, gone)
    synced = players(SYNCED, *SYNCED.players, None)
    app = await consented(stale, bindings={row_key("Zed Nobody", "C"): "99"})
    writer = FakeLeagueSheetWriter()
    first = await run(app, Sheet(stale, stale, synced), writer)
    assert first is not None
    assert (first.kind, first.outcome, first.code) == ("sync", "written", None)
    assert first.changes == ("drop Zed Nobody",)
    assert len(writer.writes) == 1
    await next_check(app)
    ordered = players(ARRANGED, *ARRANGED.players, None)
    second = await run(app, Sheet(synced, synced, ordered), writer)
    assert second is not None
    assert (second.kind, second.outcome, second.code) == ("arrange", "written", None)
    assert len(writer.writes) == 2
    assert [e.kind for e in await log_entries(app.repo)] == ["arrange", "sync"]


async def test_a_sorted_stored_tab_whose_player_changed_nhl_team_is_reread_and_tidied() -> None:
    app = await consented(IN_ORDER)
    knight = replace(ONE.roster[0], player=replace(ONE.roster[0].player, nhl_team="NYR"))
    app.yahoo_now(replace(ONE, roster=(knight, *ONE.roster[1:])), TWO)
    stored = await prepare_update(app.repo, app.snap, IN_ORDER)
    assert stored.plan is not None
    assert stored.plan.changes == ()  # the stored sheet alone would end the check
    traded = players(
        ARRANGED, s.Player("Knight, Ada", "C", "NYR", 5_000_000), *ARRANGED.players[1:]
    )
    sheet, writer = Sheet(IN_ORDER, IN_ORDER, traded), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "written", None)
    assert result.changes == ("tidy Knight, Ada",)
    assert result.moved == 0
    assert [(e.column, e.row, e.new) for e in writer.writes[0][1]] == [
        (e.column, e.row, "NYR") for e in writer.writes[0][1]
    ]
    assert sheet.calls == 3


# ---------------------------------------- without consent or the flag


@pytest.mark.parametrize("why", ["no_consent", "flag_off", "no_spreadsheet", "other_sheet"])
async def test_without_consent_or_the_flag_the_stored_sheet_still_ends_the_check(
    why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = await (setup(BEFORE, bindings={}) if why == "no_consent" else consented())
    if why == "flag_off":
        monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)
    spreadsheet = {"no_spreadsheet": None, "other_sheet": "spreadsheet-b"}.get(why, SHEET)
    sheet, writer = Sheet(), FakeLeagueSheetWriter()
    assert await run(app, sheet, writer, spreadsheet) is None
    assert sheet.calls == 0
    assert writer.writes == []
    assert await log_entries(app.repo) == []


async def test_with_the_flag_off_a_fresh_read_with_consent_arranges_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = await consented()
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)
    await app.repo.put(
        WRITE_ATTEMPTS, "old", {"at": 0.0, "deadline": 1.0, "source": "auto", "cells": 1}
    )
    sheet, writer = Sheet(BEFORE), FakeLeagueSheetWriter()
    assert await run(app, sheet, writer) is None  # an expired attempt forces the fresh read
    assert sheet.calls == 1
    assert writer.writes == []


async def test_a_refusal_with_consent_is_logged_and_no_arrange_is_tried() -> None:
    capped = replace(
        BEFORE, tabs=tuple(replace(t, cap=1) if t.name == "Pinecone" else t for t in BEFORE.tabs)
    )
    app = await consented(capped)
    preview = await prepare_update(app.repo, app.snap, capped)
    assert preview.plan is not None
    assert preview.plan.refusals
    assert preview.plan.changes == ()
    sheet, writer = Sheet(capped), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("sync", "skipped", "refusal")
    assert result.reason == preview.plan.refusals[0]
    assert sheet.calls == 1  # no arrange read
    assert writer.writes == []
    assert await app.repo.get(COLLECTION, GENERATION) is None


async def test_a_planner_refusal_is_a_logged_skip_once() -> None:
    odd = players(SYNCED, *SYNCED.players[:3], s.Player("Cy Wall", "LW", "BOS", 1_000_000.5))
    app = await consented(odd)
    writer = FakeLeagueSheetWriter()
    result = await run(app, Sheet(odd, odd), writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "skipped", "refusal")
    assert "whole-dollar" in result.reason
    assert writer.writes == []
    await next_check(app)
    await run(app, Sheet(odd, odd), writer)
    assert await log_entries(app.repo) == [result]  # a repeated skip is logged once


# ---------------------------------------------------------------- the re-checks


@pytest.mark.parametrize("kind", ["sync", "arrange"])
async def test_an_unresolved_attempt_of_either_kind_blocks(kind: Any) -> None:
    app = await consented()
    await WriteJournal(app.repo, "manual", kind).record("other", app.clock.now(), 4)
    sheet, writer = Sheet(), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.outcome, result.code) == ("skipped", "earlier_unknown")
    assert sheet.calls == 0
    assert writer.writes == []


async def withdraw(app: Setup) -> None:
    assert await withdraw_consent(app.repo)


async def rebind(app: Setup) -> None:
    await bind_tab(app.repo, "Pinecone", None)
    await bind_tab(app.repo, "Pinecone", ONE.team_key)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("consent", "consent_off"),
        ("rebind", "consent_off"),
        ("confirm", "tab_changed"),
        ("flag", "arrange_off"),
        ("attempt", "earlier_unknown"),
        ("switch", "switched_off"),
    ],
)
@pytest.mark.parametrize("when", ["plan", "send"])
async def test_a_change_mid_check_stops_the_write(
    change: str, code: str, when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the arrange's read and its plan's check (``before_write``), or between
    that check and the send (the last callback). A withdrawal before the last check
    also bumps the write generation, which that check reads before consent (TO-R5
    finding 2): ``generation_changed`` there. A changed row or tab binding fails the
    rows' own check there (``tab_changed``), before consent is read; a confirm before the
    plan is simply planned with."""
    if (change, when) == ("consent", "send"):
        code = "generation_changed"
    if (change, when) == ("rebind", "send"):
        code = "tab_changed"
    if (change, when) == ("confirm", "plan"):
        code = "refusal"
    app = await consented()

    async def happen() -> None:
        if change == "consent":
            await withdraw(app)
        elif change == "rebind":
            await rebind(app)
        elif change == "confirm":  # another player at Knight's key
            await confirm(app.repo, "Pinecone", row_key("Ada Knight", "C"), "5")
        elif change == "flag":
            monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)
        elif change == "attempt":
            await WriteJournal(app.repo, "manual", "sync").record("other", app.clock.now(), 4)
        else:
            await set_enabled(app.repo, False)

    class DuringRead(Sheet):
        async def fetch(self) -> ParsedSheet:
            if self.calls == 1 and when == "plan":
                await happen()
            return await super().fetch()

    class BeforeSend(FakeLeagueSheetWriter):
        async def write(self, tab: Any, edits: Any, **kwargs: Any) -> None:
            if when == "send":
                await happen()
            await super().write(tab, edits, **kwargs)

    writer = BeforeSend()
    result = await run(app, DuringRead(BEFORE, BEFORE, IN_ORDER), writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "skipped", code)
    if code != "refusal":
        assert result.reason == REASONS[code]
    assert writer.writes == []
    assert set(await app.repo.all(WRITE_ATTEMPTS)) == ({"other"} if change == "attempt" else set())


@pytest.mark.parametrize("at", ["claim", "last_check"])
async def test_a_withdrawal_after_the_consent_checks_sends_nothing(at: str) -> None:
    """TO-R4 finding 2: a withdrawal that lands after the arrange's consent checks,
    before its claim or during the last check's generation read, moves the write
    generation on, so no batch goes out."""
    app = await consented()
    repo = app.repo
    real_get, real_put = repo.get, repo.put
    fired: list[str] = []

    async def get(collection: str, doc_id: str) -> Any:
        doc = await real_get(collection, doc_id)
        if at == "last_check" and doc_id == GENERATION and doc and doc.get("owner") and not fired:
            fired.append(at)  # the claim holds: this is the last check's generation read
            assert await withdraw_consent(repo)
            doc = await real_get(collection, doc_id)  # the read completes after it
        return doc

    async def put(collection: str, doc_id: str, doc: Any) -> None:
        await real_put(collection, doc_id, doc)
        if at == "claim" and collection == WRITE_ATTEMPTS and not fired:
            fired.append(at)  # the attempt is recorded; the claim comes next
            assert await withdraw_consent(repo)

    repo.get = get  # type: ignore[method-assign]
    repo.put = put  # type: ignore[method-assign]
    writer = FakeLeagueSheetWriter()
    result = await run(app, Sheet(BEFORE, BEFORE, IN_ORDER), writer)
    assert fired == [at]
    assert result is not None
    assert (result.kind, result.code) == ("arrange", "generation_changed")
    assert writer.writes == []
    assert await real_get(COLLECTION, TAB_BINDINGS) is not None
    assert CONSENT not in (await real_get(COLLECTION, TAB_BINDINGS) or {})
    assert (await real_get(COLLECTION, GENERATION) or {}).get("owner") is None  # released
    assert await app.repo.all(WRITE_ATTEMPTS) == {}


@pytest.mark.parametrize(
    "case", ["failed_bump", "overlapping_off", "after_generation_read", "off_and_on"]
)
async def test_a_withdrawal_during_the_last_check_sends_nothing_without_the_bump(
    case: str,
) -> None:
    """TO-R5 finding 2: the last check reads consent after the claimed generation, so
    a withdrawal that completes during or after that read stops the batch even when
    the generation still looks claimed: its bump failed (``failed_bump``), a second
    "off" returned while the first's bump is pending (``overlapping_off``), or the
    bump came after the generation was read (``after_generation_read``). Consent
    given again since (``off_and_on``, the same identities) is not the plan's: its
    ``consent_rev`` moved on."""
    app = await consented()
    repo = app.repo
    real_get, real_versioned = repo.get, repo.get_versioned
    fired: list[str] = []
    failing = False
    gate, entered = asyncio.Event(), asyncio.Event()
    held = False
    first: asyncio.Task[bool] | None = None

    async def get_versioned(collection: str, doc_id: str) -> Any:
        nonlocal failing, held
        if doc_id == GENERATION and failing:
            failing = False
            raise RepositoryError("project fha-prod refused", detail="HTTP 503")
        if doc_id == GENERATION and held:
            held = False
            entered.set()
            await gate.wait()
        return await real_versioned(collection, doc_id)

    async def get(collection: str, doc_id: str) -> Any:
        nonlocal failing, held, first
        doc = await real_get(collection, doc_id)
        if doc_id != GENERATION or not doc or not doc.get("owner") or fired:
            return doc
        fired.append(case)  # the claim holds: this is the last check's generation read
        if case == "failed_bump":
            failing = True
            assert await withdraw_consent(repo)  # off, though the bump failed
        elif case == "overlapping_off":
            held = True
            first = asyncio.create_task(withdraw_consent(repo))
            await entered.wait()  # the first "off" is at its bump
            assert not await withdraw_consent(repo)  # the second returns: already off
        else:
            given = (await real_get(COLLECTION, TAB_BINDINGS) or {})[CONSENT]
            assert await withdraw_consent(repo)  # healthy, after the read
            if case == "off_and_on":  # a later confirm saves the same consent again
                await update_document(
                    repo, COLLECTION, TAB_BINDINGS, lambda d: {**(d or {}), CONSENT: given}
                )
            return doc  # the read came back before it
        return await real_get(collection, doc_id)  # a fresh snapshot: still claimed

    repo.get = get  # type: ignore[method-assign]
    repo.get_versioned = get_versioned  # type: ignore[method-assign]
    writer = FakeLeagueSheetWriter()
    result = await run(app, Sheet(BEFORE, BEFORE, IN_ORDER), writer)
    if first is not None:
        gate.set()
        assert await first
    assert fired == [case]
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "skipped", "consent_off")
    assert writer.writes == []
    assert (CONSENT in (await real_get(COLLECTION, TAB_BINDINGS) or {})) == (case == "off_and_on")
    assert (await real_get(COLLECTION, GENERATION) or {}).get("owner") is None  # released
    assert await app.repo.all(WRITE_ATTEMPTS) == {}


async def test_a_generation_moved_between_the_arrange_read_and_its_claim_sends_nothing() -> None:
    app = await consented()

    class AnotherWrite(Sheet):
        async def fetch(self) -> ParsedSheet:
            if self.calls == 1:  # the arrange's read, after its G0
                await update_document(
                    app.repo,
                    COLLECTION,
                    GENERATION,
                    lambda d: {"gen": (d or {"gen": 0})["gen"] + 1},
                )
            return await super().fetch()

    writer = FakeLeagueSheetWriter()
    result = await run(app, AnotherWrite(BEFORE, BEFORE), writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == (
        "arrange",
        "skipped",
        "generation_changed",
    )
    assert result.reason == "the tab changed since it was read"
    assert writer.writes == []
    assert await app.repo.all(WRITE_ATTEMPTS) == {}


@pytest.mark.parametrize(
    ("change", "code"), [("confirm", "ordering_unverified"), ("rebind", "binding_changed")]
)
async def test_a_binding_changed_during_the_write_is_written_but_not_confirmed(
    change: str, code: str
) -> None:
    app = await consented()

    class ThenChange(FakeLeagueSheetWriter):
        async def write(self, tab: Any, edits: Any, **kwargs: Any) -> None:
            await super().write(tab, edits, **kwargs)
            if change == "confirm":  # another player confirmed at Knight's final key
                await confirm(app.repo, "Pinecone", row_key("Knight, Ada", "C"), "5")
            else:
                await rebind(app)

    result = await run(app, Sheet(BEFORE, BEFORE, IN_ORDER), ThenChange())
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "written", code)
    assert result.reason == REASONS[code]
    assert result.reason.startswith("the order was written but not confirmed: ")
    assert await app.repo.all(WRITE_ATTEMPTS) == {}
    assert (await log_entries(app.repo))[0].kind == "arrange"


async def test_the_team_key_of_a_missing_team_never_arranges() -> None:
    app = await consented()
    app.yahoo_now(TWO)  # my team is gone from the fresh rosters: a problem, as today
    sheet, writer = Sheet(BEFORE), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("sync", "skipped", "problem_no_team")
    assert sheet.calls == 0  # refused on the stored copy, before any consent check
    assert writer.writes == []


@pytest.mark.parametrize("sheet_id", [None, 99])
async def test_a_tab_recreated_between_the_two_reads_voids_consent(sheet_id: int | None) -> None:
    """The arrange's own read finds Pinecone with another Google tab ID (or none)."""
    app = await consented()
    recreated = replace(
        BEFORE,
        tabs=tuple(
            replace(t, sheet_id=sheet_id) if t.name == "Pinecone" else t for t in BEFORE.tabs
        ),
    )
    writer = FakeLeagueSheetWriter()
    result = await run(app, Sheet(BEFORE, recreated), writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "skipped", "consent_off")
    assert writer.writes == []


def with_tab_ids(sheet: ParsedSheet, sheet_id: int | None) -> ParsedSheet:
    """``sheet`` with every tab's Google tab ID set to ``sheet_id``."""
    return replace(sheet, tabs=tuple(replace(t, sheet_id=sheet_id) for t in sheet.tabs))


UPLOAD = with_tab_ids(BEFORE, None)  # BEFORE as an Admin .xlsx upload stores it


async def store_upload(app: Setup) -> None:
    """Replace the stored sheet with an upload-shaped copy, fresh and in sync."""
    await read_league_sheet(app.repo, Sheet(UPLOAD), app.clock)


async def test_an_uploaded_copy_with_live_consent_reads_fresh_and_arranges() -> None:
    """TO-R4 finding 3: the stored copy has no tab IDs, so it can't void consent."""
    app = await consented()
    await store_upload(app)
    sheet, writer = Sheet(BEFORE, BEFORE, IN_ORDER), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "written", None)
    assert result.moved == MOVED
    assert len(writer.writes) == 1
    assert sheet.calls == 3  # the check's fresh read, the arrange's own, the read-back


async def test_an_uploaded_copy_of_a_recreated_tab_reads_fresh_and_sends_nothing() -> None:
    """The live tab has a new Google tab ID: the fresh read voids consent."""
    app = await consented()
    await store_upload(app)
    recreated = with_tab_ids(BEFORE, 99)
    sheet, writer = Sheet(recreated, recreated), FakeLeagueSheetWriter()
    result = await run(app, sheet, writer)
    assert result is not None
    assert (result.kind, result.outcome, result.code) == ("arrange", "skipped", "consent_off")
    assert writer.writes == []
    assert sheet.calls == 2  # the check's fresh read and the arrange's own
    assert await consent_holds(app.repo, SHEET, BEFORE, "Pinecone", ONE.team_key)  # still stored


@pytest.mark.parametrize("why", ["no_consent", "rebound"])
async def test_an_uploaded_copy_without_consent_ends_the_check(why: str) -> None:
    """No consent, or consent for another binding: zero Google reads, as before."""
    app = await (setup(BEFORE, bindings={}) if why == "no_consent" else consented())
    if why == "rebound":  # Pinecone unbound and bound again: a new tab_rev
        await bind_tab(app.repo, "Pinecone", None)
        await bind_tab(app.repo, "Pinecone", ONE.team_key)
    await store_upload(app)
    sheet, writer = Sheet(), FakeLeagueSheetWriter()
    assert await run(app, sheet, writer) is None
    assert sheet.calls == 0
    assert writer.writes == []


@pytest.mark.parametrize("failing", ["every_read", "consent_read"])
async def test_a_storage_failure_in_the_last_check_sends_nothing(
    failing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Storage failing for the whole last check (its generation read fails first),
    or only for its final consent read, after the claim held (TO-R5 finding 2)."""
    app = await consented()
    real = app.repo.get

    class StorageDown(FakeLeagueSheetWriter):
        async def write(self, tab: Any, edits: Any, **kwargs: Any) -> None:
            async def down(collection: str, doc_id: str) -> Any:
                if failing == "consent_read" and doc_id != TAB_BINDINGS:
                    return await real(collection, doc_id)
                raise RepositoryError("down")

            monkeypatch.setattr(app.repo, "get", down)
            await super().write(tab, edits, **kwargs)

    writer = StorageDown()
    result = await run(app, Sheet(BEFORE, BEFORE), writer)
    assert result is not None
    assert (result.kind, result.code) == ("arrange", "storage_failed")
    assert writer.writes == []
