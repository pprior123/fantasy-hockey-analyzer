"""The write generation (plan docs/plans/tab-order.md §0.9; TO-R1 F1, F4; TO-S2 point 1):
every journaled write reads G0 just before the fresh sheet read it plans from, claims
the generation when recording its attempt, must still hold it in the last check, and
releases it in the ``finally``. So a plan is sent only if no other write was in
flight or finished between its read and its send."""

import asyncio
from typing import Any, cast

import pytest

from fha.services import sheet_arrange
from fha.services.free_agents import set_aav_override
from fha.services.league_sheet import COLLECTION, bind_tab
from fha.services.sheet_arrange import write_arrange
from fha.services.sheet_auto import REASONS
from fha.services.sheet_tidy import confirm_tidy
from fha.services.sheet_update import (
    ATTEMPT_SECONDS,
    GENERATION,
    RELEASE_FAILED,
    WRITE_ATTEMPTS,
    AttemptSource,
    WriteJournal,
    prepare_update,
    read_generation,
    write_update,
)
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.memory import InMemoryRepository
from fha.storage.repository import RepositoryError, Version
from tests.unit.services.repos import AfterClaim
from tests.unit.services.test_league_sheet_service import ONE, TAB_TWO, TWO
from tests.unit.services.test_sheet_arrange_service import LOST, SYNCED
from tests.unit.services.test_sheet_arrange_write import ARRANGED, planned_repo
from tests.unit.services.test_sheet_tidy import SHEET
from tests.unit.services.test_sheet_tidy import preview as tidy_preview
from tests.unit.services.test_sheet_update_service import AFTER, BEFORE, Reads, live, snapshot

T0 = 1_800_000_000.0


class Clock:
    def __init__(self, at: float = T0) -> None:
        self.at = at

    def now(self) -> float:
        return self.at


class Hooked(Reads):
    """``Reads`` that runs ``hook`` during its first fetch: after the reader took G0,
    before the plan is made from what it reads."""

    def __init__(self, hook: Any, *sheets: Any) -> None:
        super().__init__(*sheets)
        self.hook = hook

    async def fetch(self) -> Any:
        if self.hook is not None:
            hook, self.hook = self.hook, None
            await hook()
        return await super().fetch()


class FailingRelease(InMemoryRepository):
    """Fails every write of the generation that clears its owner, while ``failing``."""

    failing = True

    async def put_if(self, collection: str, doc_id: str, doc: Any, version: Version) -> None:
        mine = (collection, doc_id) == (COLLECTION, GENERATION)
        if self.failing and mine and "owner" not in doc:
            raise RepositoryError("generation release lost")
        await super().put_if(collection, doc_id, doc, version)


async def setup(repo: InMemoryRepository | None = None) -> InMemoryRepository:
    """A repo where both writers can run: the sync's row-9 salary, and SYNCED planned."""
    if repo is not None:
        await bind_tab(repo, "Pinecone", ONE.team_key)
        await bind_tab(repo, "Maple", TWO.team_key)
    repo = await planned_repo(repo)
    await set_aav_override(repo, "3", 8_000_000)
    return repo


async def sync(
    repo: InMemoryRepository,
    *reads: Any,
    source: Any = None,
    by: AttemptSource = "manual",
    clock: Clock | None = None,
    before_post: Any = None,
):  # type: ignore[no-untyped-def]
    """A journaled roster sync (row 9 ticked) of BEFORE's plan."""
    snap = await snapshot()
    digest = (await prepare_update(repo, snap, BEFORE, (9,))).digest
    writer = FakeLeagueSheetWriter()
    result = await write_update(
        repo,
        clock or Clock(),
        source or Reads(*reads),
        writer,
        snap,
        digest,
        (9,),
        journal=WriteJournal(repo, by),
        before_post=before_post,
    )
    return result, writer


async def arrange(
    repo: InMemoryRepository,
    *reads: Any,
    source: Any = None,
    clock: Clock | None = None,
    before_post: Any = None,
):  # type: ignore[no-untyped-def]
    writer = FakeLeagueSheetWriter()
    result = await write_arrange(
        repo,
        clock or Clock(),
        source or Reads(*reads),
        writer,
        await snapshot(),
        by="manual",
        before_post=before_post,
    )
    return result, writer


async def generation(repo: InMemoryRepository) -> Any:
    return await repo.get(COLLECTION, GENERATION)


def unarranged() -> Any:
    return live(SYNCED, TAB_TWO)


def arranged() -> Any:
    return live(ARRANGED, TAB_TWO)


# ---------------------------------------------------------------- the generation


async def test_a_write_claims_the_generation_and_releases_it() -> None:
    repo = await setup()
    assert await generation(repo) is None
    assert await read_generation(repo) == 0
    seen: list[Any] = []

    async def peek() -> None:
        seen.append(await generation(repo))

    result, writer = await sync(repo, BEFORE, AFTER, before_post=peek)
    assert result.kind == "written", result.message
    assert len(writer.writes) == 1
    assert seen == [{"gen": 1, "owner": result.attempt_id, "deadline": T0 + ATTEMPT_SECONDS}]
    assert await generation(repo) == {"gen": 2}
    assert result.release_failed is False
    assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_an_unknown_outcome_still_releases_and_keeps_its_attempt() -> None:
    repo = await setup()
    writer = FakeLeagueSheetWriter(LOST)
    snap = await snapshot()
    digest = (await prepare_update(repo, snap, BEFORE, (9,))).digest
    result = await write_update(
        repo,
        Clock(),
        Reads(BEFORE, BEFORE),  # the lost answer's check: no change yet
        writer,
        snap,
        digest,
        (9,),
        journal=WriteJournal(repo, "manual"),
    )
    assert (result.kind, result.code) == ("unknown", "lost_answer")
    assert await generation(repo) == {"gen": 2}
    assert set(await repo.all(WRITE_ATTEMPTS)) == {result.attempt_id}


# ---------------------------------------------------------------- F1: interleavings


async def test_a_sync_completing_inside_an_arrange_window_refuses_the_arrange() -> None:
    repo = await setup()
    inner: list[Any] = []

    async def the_sync() -> None:  # between the arrange's G0 and its claim
        inner.append(await sync(repo, BEFORE, AFTER))

    result, writer = await arrange(repo, source=Hooked(the_sync, unarranged()))
    ((synced, sync_writer),) = inner
    assert synced.kind == "written", synced.message
    assert len(sync_writer.writes) == 1
    assert (result.kind, result.code) == ("refused", "generation_changed")
    assert result.message == "Nothing was written: the tab changed since it was read."
    assert writer.writes == []
    assert await generation(repo) == {"gen": 2}  # the sync's claim and release only
    assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_an_arrange_completing_inside_a_sync_window_refuses_the_sync() -> None:
    repo = await setup()
    inner: list[Any] = []

    async def the_arrange() -> None:
        inner.append(await arrange(repo, unarranged(), arranged()))

    result, writer = await sync(repo, source=Hooked(the_arrange, BEFORE))
    ((arranged_result, arrange_writer),) = inner
    assert arranged_result.kind == "written", arranged_result.message
    assert len(arrange_writer.writes) == 1
    assert (result.kind, result.code) == ("refused", "generation_changed")
    assert result.message == "Nothing was written: the tab changed since it was read."
    assert writer.writes == []
    assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_a_writer_starting_inside_another_ones_claim_is_refused_and_the_first_writes() -> (
    None
):
    """The attempt records refuse first where they already did (an ordering write
    waits for any attempt; a sync for an ordering one); the claim refuses the case
    they let through, a manual sync during a sync (TO-S2 point 1)."""
    cases = (
        ("sync", "arrange", "earlier_unknown"),
        ("arrange", "sync", "arrange_unconfirmed"),
        ("sync", "sync", "write_in_progress"),
    )
    for first, second_kind, code in cases:
        repo = await setup()
        inner: list[Any] = []

        async def second(kind: str = second_kind, repo: Any = repo, inner: Any = inner) -> None:
            if kind == "arrange":
                inner.append(await arrange(repo, unarranged()))
            else:
                inner.append(await sync(repo, BEFORE))

        if first == "sync":
            result, writer = await sync(repo, BEFORE, AFTER, before_post=second)
        else:
            result, writer = await arrange(repo, unarranged(), arranged(), before_post=second)
        ((refused, refused_writer),) = inner
        assert (refused.kind, refused.code) == ("refused", code), (first, second_kind)
        assert refused_writer.writes == []
        assert result.kind == "written", result.message
        assert len(writer.writes) == 1
        assert await generation(repo) == {"gen": 2}
        assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_a_manual_sync_reading_g0_while_another_write_is_in_flight_is_refused() -> None:
    """TO-S2 point 1: G0 read after the other write's claim; the other write releases
    before this one claims. Neither check is fooled."""
    repo = await setup()
    claimed, read, done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def in_flight() -> None:  # the first write's last check: claimed, not sent
        claimed.set()
        await read.wait()

    async def after_g0() -> None:  # the second write's fresh read: G0 already taken
        await claimed.wait()
        read.set()
        await done.wait()

    async def first() -> Any:
        try:
            return await arrange(repo, unarranged(), arranged(), before_post=in_flight)
        finally:
            done.set()

    (first_result, first_writer), (second_result, second_writer) = await asyncio.gather(
        first(), sync(repo, source=Hooked(after_g0, BEFORE))
    )
    assert first_result.kind == "written", first_result.message
    assert len(first_writer.writes) == 1
    assert (second_result.kind, second_result.code) == ("refused", "generation_changed")
    assert second_writer.writes == []
    assert await generation(repo) == {"gen": 2}


# ---------------------------------------------------------------- release and takeover


async def test_a_failed_release_keeps_the_result_and_blocks_every_write_until_its_deadline() -> (
    None
):
    repo = await setup(FailingRelease())
    result, writer = await sync(repo, BEFORE, AFTER)
    assert (result.kind, result.applied) == ("written", "yes")
    assert len(writer.writes) == 1
    assert result.release_failed is True
    assert result.message.endswith(" " + RELEASE_FAILED)
    assert RELEASE_FAILED == (
        "The app couldn't finish recording this write: other writes wait up to 10 minutes."
    )
    held = await generation(repo)
    assert (held["gen"], held["owner"]) == (1, result.attempt_id)
    repo.failing = False

    soon = Clock(T0 + ATTEMPT_SECONDS - 1)
    for refused, refused_writer in (
        await sync(repo, BEFORE, clock=soon),
        await sync(repo, BEFORE, by="auto", clock=soon),
        await arrange(repo, unarranged(), clock=soon),
    ):
        assert (refused.kind, refused.code) == ("refused", "write_in_progress")
        assert refused_writer.writes == []
    assert await generation(repo) == held

    later = Clock(T0 + ATTEMPT_SECONDS)
    taken, taken_writer = await sync(repo, BEFORE, clock=later)
    assert (taken.kind, taken.code) == ("refused", "write_interrupted")
    assert taken.message == "Nothing was written: an earlier write was interrupted: try again."
    assert taken_writer.writes == []
    again, again_writer = await sync(repo, BEFORE, AFTER, clock=later)
    assert again.kind == "written", again.message
    assert len(again_writer.writes) == 1


async def test_an_expired_claim_is_taken_over_that_request_refuses_and_the_next_writes() -> None:
    repo = await setup()
    await repo.put(COLLECTION, GENERATION, {"gen": 3, "owner": "dead", "deadline": T0})
    result, writer = await arrange(repo, unarranged())
    assert (result.kind, result.code) == ("refused", "write_interrupted")
    assert writer.writes == []
    assert await generation(repo) == {"gen": 4}
    assert await repo.all(WRITE_ATTEMPTS) == {}  # its attempt record cleared, nothing sent

    result, writer = await arrange(repo, unarranged(), arranged())
    assert result.kind == "written", result.message
    assert await generation(repo) == {"gen": 6}


async def test_a_write_whose_claim_was_taken_over_before_sending_sends_nothing() -> None:
    """The last check: a write that outlived its deadline before sending (its claim
    taken over by a later request) refuses, and its release leaves the new state."""
    repo = await setup()
    clock = Clock()
    inner: list[Any] = []

    async def outlived() -> None:
        clock.at = T0 + ATTEMPT_SECONDS
        inner.append(await sync(repo, BEFORE, clock=Clock(clock.at)))

    result, writer = await sync(repo, BEFORE, AFTER, clock=clock, before_post=outlived)
    ((taken, _),) = inner
    assert taken.code == "write_interrupted"
    assert (result.kind, result.code) == ("refused", "generation_changed")
    assert writer.writes == []
    assert await generation(repo) == {"gen": 2}  # claimed, then taken over; no release


class ExpiringRead(InMemoryRepository):
    """Moves ``clock`` to ``to`` while the last check reads the claimed generation
    (the first generation read that finds an owner)."""

    def __init__(self, clock: Clock, to: float) -> None:
        super().__init__()
        self.clock, self.to, self.armed = clock, to, True

    async def get(self, collection: str, doc_id: str) -> Any:
        doc = await super().get(collection, doc_id)
        claimed = doc is not None and doc.get("owner") is not None
        if self.armed and (collection, doc_id) == (COLLECTION, GENERATION) and claimed:
            self.armed = False
            self.clock.at = self.to
        return doc


@pytest.mark.parametrize("during", ["generation_read", "callers_check"])
async def test_a_claim_expiring_during_the_last_check_sends_nothing(during: str) -> None:
    """TO-R2 finding 1, TO-R5 finding 2: the deadline clause alone. The claim is
    still this write's (same owner and generation, no takeover); the clock reaches
    its deadline while the last check reads the generation, or during the caller's
    check after it (the last read before the send), so the check judges by that
    later time: nothing sent. One second earlier, the same write goes through."""
    for at, kind, code in (
        (T0 + ATTEMPT_SECONDS, "refused", "generation_changed"),
        (T0 + ATTEMPT_SECONDS - 1, "written", None),
    ):
        clock = Clock()
        repo = await setup(ExpiringRead(clock, at))
        repo.armed = during == "generation_read"
        checked: list[float] = []

        async def late(
            clock: Clock = clock, at: float = at, checked: list[float] = checked
        ) -> None:
            if during == "callers_check":
                clock.at = at
            checked.append(clock.at)

        result, writer = await sync(repo, BEFORE, AFTER, clock=clock, before_post=late)
        assert (result.kind, result.code) == (kind, code), (during, at)
        assert repo.armed is False  # armed only for the generation read, and it fired
        assert checked == [at]  # the caller's check ran after that read, at the late time
        assert len(writer.writes) == (kind == "written"), at
        assert await generation(repo) == {"gen": 2}  # claimed, then released


# ---------------------------------------------------------------- manual and automatic


async def test_a_late_manual_sync_against_the_automatic_one_and_the_inverse() -> None:
    """The automatic sync is refused by the manual one's attempt record (F4's rule
    at its first check); the manual sync, which only warns about a sync attempt, by
    the automatic one's claim."""
    for first, second, code in (
        ("auto", "manual", "write_in_progress"),
        ("manual", "auto", "earlier_unknown"),
    ):
        repo = await setup()
        inner: list[Any] = []

        async def late(repo: Any = repo, by: Any = second, inner: Any = inner) -> None:
            inner.append(await sync(repo, BEFORE, by=by))

        result, writer = await sync(repo, BEFORE, AFTER, by=first, before_post=late)
        ((refused, refused_writer),) = inner
        assert (refused.kind, refused.code) == ("refused", code), first
        assert refused_writer.writes == []
        assert result.kind == "written", result.message
        assert len(writer.writes) == 1


async def test_the_automatic_last_check_blocks_on_a_new_unresolved_attempt_of_either_kind() -> None:
    """F4: an attempt recorded meanwhile (after the claim, before the last check) with
    no claim of its own (a legacy writer) still stops the automatic sync; a manual
    sync is only warned about a sync attempt."""
    for record in ({}, {"kind": "sync"}, {"kind": "arrange"}):
        repo = cast(AfterClaim, await setup(AfterClaim()))

        async def recorded(repo: Any = repo, record: Any = record) -> None:
            doc = {"at": T0, "deadline": T0 + 60, "source": "manual", "cells": 4, **record}
            await repo.put(WRITE_ATTEMPTS, "legacy", doc)

        repo.hook = recorded
        result, writer = await sync(repo, BEFORE, by="auto")
        assert repo.hook is None, record  # it ran
        assert (result.kind, result.code) == ("refused", "earlier_unknown"), record
        assert writer.writes == []
    repo = cast(AfterClaim, await setup(AfterClaim()))

    async def a_sync(repo: Any = repo) -> None:
        doc = {"at": T0, "deadline": T0 + 60, "source": "auto", "cells": 4, "kind": "sync"}
        await repo.put(WRITE_ATTEMPTS, "other", doc)

    repo.hook = a_sync
    result, writer = await sync(repo, BEFORE, AFTER)
    assert repo.hook is None
    assert result.kind == "written", result.message


def test_the_automatic_banner_words_the_new_refusals() -> None:
    assert REASONS["write_in_progress"] == "another write is in progress"
    assert REASONS["write_interrupted"] == "an earlier write was interrupted: try again"
    assert REASONS["generation_changed"] == "the tab changed since it was read"


async def test_a_tidy_confirm_words_a_refused_claim(monkeypatch: Any) -> None:
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", True)
    repo = await setup()
    shown = await tidy_preview(unarranged(), repo)
    assert shown.digest is not None, shown.problem
    await repo.put(COLLECTION, GENERATION, {"gen": 0, "owner": "busy", "deadline": T0 + 1})
    writer = FakeLeagueSheetWriter()
    result = await confirm_tidy(
        repo,
        Clock(),
        Reads(unarranged()),
        writer,
        await snapshot(),
        SHEET,
        shown.digest,
        shown.update.consent_rev,
    )
    assert (result.kind, result.code) == ("refused", "write_in_progress")
    assert result.message == "Nothing was written: another write is in progress."
    assert writer.writes == []


async def test_a_storage_failure_on_the_generation_sends_nothing(monkeypatch: Any) -> None:
    repo = await setup()
    get, put_if = repo.get, repo.put_if

    async def unreadable(collection: str, doc_id: str) -> Any:
        if (collection, doc_id) == (COLLECTION, GENERATION):
            raise RepositoryError("down")
        return await get(collection, doc_id)

    monkeypatch.setattr(repo, "get", unreadable)
    result, writer = await sync(repo, BEFORE, AFTER)  # G0 can't be read
    assert (result.kind, result.code) == ("unreadable", "storage_failed")
    assert writer.writes == []
    monkeypatch.setattr(repo, "get", get)

    async def unwritable(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        if (collection, doc_id) == (COLLECTION, GENERATION):
            raise RepositoryError("down")
        await put_if(collection, doc_id, doc, version)

    monkeypatch.setattr(repo, "put_if", unwritable)
    result, writer = await sync(repo, BEFORE, AFTER)  # the claim can't be saved
    assert (result.kind, result.code) == ("unreadable", "storage_failed")
    assert writer.writes == []
    assert await repo.all(WRITE_ATTEMPTS) == {}
    assert await generation(repo) is None


# ---------------------------------------------------------------- paths that send nothing


async def test_paths_that_send_nothing_never_touch_the_generation() -> None:
    repo = await setup()
    result, _ = await sync(repo, AFTER)  # the tab already holds the update
    assert result.kind == "up_to_date", result.message
    result, _ = await arrange(repo, arranged())
    assert result.kind == "up_to_date", result.message
    stale = await write_update(  # not the preview's plan
        repo,
        Clock(),
        Reads(BEFORE),
        FakeLeagueSheetWriter(),
        await snapshot(),
        "stale",
        (9,),
        journal=WriteJournal(repo, "manual"),
    )
    assert (stale.kind, stale.code) == ("refused", "tab_changed")
    await WriteJournal(repo, "manual", "arrange").record("open", T0, 3)
    result, _ = await arrange(repo, unarranged())  # refused before recording
    assert (result.kind, result.code) == ("refused", "earlier_unknown")
    assert await generation(repo) is None
