"""Tidying the owner's tab and consent to keep it in order (plan
docs/plans/tab-order.md §0.5, §0.6; TO-4a): the signed preview, the confirm,
the zero-edit "Keep in order", consent's identities and its withdrawal, and
``binding_rev`` and the tab's ``tab_rev`` (§0.9)."""

from dataclasses import replace
from typing import Any

import pytest

from fha.services import sheet_arrange
from fha.services.free_agents import row_key
from fha.services.league_sheet import (
    BINDING_REV,
    COLLECTION,
    CONSENT_REV,
    TAB_BINDINGS,
    bind_tab,
)
from fha.services.sheet_tidy import (
    CHANGED,
    CONSENT,
    WITHDRAWN,
    confirm_tidy,
    consent_holds,
    keep_in_order,
    preview_tidy,
    spreadsheet_hash,
    withdraw_consent,
)
from fha.services.sheet_update import GENERATION, WRITE_ATTEMPTS
from fha.sources.league_sheet.models import LeagueSheetError
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.memory import InMemoryRepository
from fha.storage.repository import RepositoryError
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import BeforeLastCheck
from tests.unit.services.repos import confirm as confirm_entry
from tests.unit.services.test_league_sheet_service import ONE, TAB_TWO, TWO, Interleaved
from tests.unit.services.test_sheet_arrange_service import SYNCED
from tests.unit.services.test_sheet_arrange_write import (
    ARRANGED,
    NEW_KEY,
    OLD_KEY,
    pinecone,
    planned_repo,
)
from tests.unit.services.test_sheet_update_service import Clock, Reads, bound_repo, live, snapshot

SHEET = "spreadsheet-a"  # the configured LEAGUE_SHEET_ID, in these tests
OTHER_SHEET = "spreadsheet-b"

# ARRANGED with the two goalies swapped: already tidy, only out of order.
PERMUTED = replace(
    ARRANGED,
    players=[*ARRANGED.players[:2], ARRANGED.players[3], ARRANGED.players[2]],
)


@pytest.fixture(autouse=True)
def arranging_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", True)


def recreated(sheet: Any, sheet_id: int | None = 99) -> Any:
    """``sheet`` with Pinecone's Google tab ID changed: the tab was recreated."""
    tabs = tuple(replace(t, sheet_id=sheet_id) if t.name == "Pinecone" else t for t in sheet.tabs)
    return replace(sheet, tabs=tabs)


async def preview(read: Any, repo: InMemoryRepository, sheet: str = SHEET) -> Any:
    return await preview_tidy(repo, Clock(), Reads(read), await snapshot(), sheet)


async def confirm(
    digest: str | None,
    *reads: Any,
    repo: InMemoryRepository,
    sheet: str = SHEET,
    before_post: Any = None,
    rev: int | None = None,
    writer: FakeLeagueSheetWriter | None = None,
):  # type: ignore[no-untyped-def]
    writer = writer or FakeLeagueSheetWriter()
    result = await confirm_tidy(
        repo,
        Clock(),
        Reads(*reads),
        writer,
        await snapshot(),
        sheet,
        digest or "",
        await consent_rev(repo) if rev is None else rev,
        before_post=before_post,
    )
    return result, writer


async def keep(
    digest: str | None,
    read: Any,
    repo: InMemoryRepository,
    sheet: str = SHEET,
    rev: int | None = None,
) -> Any:
    rev = await consent_rev(repo) if rev is None else rev
    return await keep_in_order(
        repo, Clock(), Reads(read), await snapshot(), sheet, digest or "", rev
    )


async def consent_rev(repo: InMemoryRepository) -> int:
    """The bindings' consent_rev now: the revision a preview taken now would sign
    (read past any test hook on ``repo.get``)."""
    doc = await InMemoryRepository.get(repo, COLLECTION, TAB_BINDINGS)
    return int((doc or {}).get(CONSENT_REV, 0))


async def consent(repo: InMemoryRepository) -> Any:
    doc = await repo.get(COLLECTION, TAB_BINDINGS)
    return None if doc is None else doc.get(CONSENT)


async def rev(repo: InMemoryRepository) -> Any:
    doc = await repo.get(COLLECTION, TAB_BINDINGS)
    return None if doc is None else doc.get(BINDING_REV)


async def holds(repo: InMemoryRepository, read: Any, sheet: str = SHEET) -> bool:
    return await consent_holds(repo, sheet, read, "Pinecone", ONE.team_key)


async def kept_repo() -> InMemoryRepository:
    """A bound repo whose arranged tab has consent, from "Keep in order"."""
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("up_to_date", None), result.message
    return repo


# ---------------------------------------------------------------- the confirm


async def test_a_confirmed_tidy_writes_persists_its_rebinds_and_then_saves_consent() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    assert (shown.problem, shown.consent) == (None, False)
    assert shown.digest is not None
    assert len(shown.update.plan.edits) == 14

    result, writer = await confirm(
        shown.digest, live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo
    )

    assert (result.kind, result.code, result.applied) == ("written", None, "yes"), result.message
    assert result.message == (
        "Written: 14 cells on Pinecone. It is in order, and PAYROLL is still $17,650,000. "
        "The app will keep it in order."
    )
    assert len(writer.writes) == 1
    bound = await pinecone(repo)
    assert OLD_KEY not in bound
    assert bound[NEW_KEY]["player_id"] == "2"  # the rebind
    assert await consent(repo) == {
        "spreadsheet": spreadsheet_hash(SHEET),
        "tab": "Pinecone",
        "sheet_id": 1,
        "team_key": ONE.team_key,
        "tab_rev": 1,  # Pinecone's: bound first
        "since": Clock().now(),
    }
    assert SHEET not in str(await repo.get(COLLECTION, TAB_BINDINGS))  # only its hash
    assert await holds(repo, live(ARRANGED, TAB_TWO))
    assert (await preview(live(ARRANGED, TAB_TWO), repo)).consent


async def test_a_permute_only_confirm_moves_rows_and_saves_consent() -> None:
    repo = await bound_repo()
    shown = await preview(live(PERMUTED, TAB_TWO), repo)
    plan = shown.update.plan
    assert {c.action for c in plan.changes} == {"move"}
    assert plan.rebinds == ()

    result, writer = await confirm(
        shown.digest, live(PERMUTED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo
    )

    assert (result.kind, result.code) == ("written", None), result.message
    assert writer.writes[0][1] == plan.edits
    assert (await consent(repo))["sheet_id"] == 1


async def test_a_change_between_preview_and_confirm_is_refused_and_nothing_written() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    for changed in (
        live(PERMUTED, TAB_TWO),  # the tab's cells
        recreated(live(SYNCED, TAB_TWO)),  # the tab, recreated
    ):
        result, writer = await confirm(shown.digest, changed, repo=repo)
        assert (result.kind, result.code) == ("refused", "tab_changed")
        assert result.message == (
            "Nothing was written: the tab or your roster changed since the preview. "
            "Check the new preview."
        )
        assert writer.writes == []
    result, writer = await confirm(
        shown.digest, live(SYNCED, TAB_TWO), repo=repo, sheet=OTHER_SHEET
    )
    assert (result.code, writer.writes) == ("tab_changed", [])  # another spreadsheet
    await bind_tab(repo, "Pinecone", None)  # the tab rebound to its team: tab_rev moved
    await bind_tab(repo, "Pinecone", ONE.team_key)
    result, writer = await confirm(shown.digest, live(SYNCED, TAB_TWO), repo=repo)
    assert (result.code, writer.writes) == ("tab_changed", [])
    assert await consent(repo) is None
    assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_a_binding_change_during_the_write_leaves_rebinds_and_consent_unsaved() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)

    async def rebind_pinecone() -> None:  # just before the batch is sent
        await bind_tab(repo, "Pinecone", None)
        await bind_tab(repo, "Pinecone", ONE.team_key)

    result, writer = await confirm(
        shown.digest,
        live(SYNCED, TAB_TWO),
        live(ARRANGED, TAB_TWO),
        repo=repo,
        before_post=rebind_pinecone,
    )

    assert (result.kind, result.code, result.applied) == ("written", "binding_changed", "yes")
    assert result.message == (
        "Written: 14 cells on Pinecone, but the ordering isn't verified: the tab or its "
        "binding changed during the write. Open Tidy my tab again."
    )
    assert len(writer.writes) == 1
    assert await pinecone(repo) == {}  # the rebind dropped the rows; no rebind persisted
    assert await consent(repo) is None
    assert await repo.all(WRITE_ATTEMPTS) == {}  # the cells are verified


async def test_a_row_changed_before_the_last_check_is_refused_in_the_tidys_words() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    writer = BeforeLastCheck(lambda: confirm_entry(repo, "Pinecone", NEW_KEY, "1"))
    result, _ = await confirm(shown.digest, live(SYNCED, TAB_TWO), repo=repo, writer=writer)
    assert (result.kind, result.code) == ("refused", "tab_changed")
    assert result.message == (
        "Nothing was written: the tab or your roster changed since the preview. "
        "Check the new preview."
    )
    assert writer.writes == []
    assert await consent(repo) is None


async def test_another_tab_rebound_during_the_write_leaves_consent_saved() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)

    async def rebind_maple() -> None:
        await bind_tab(repo, "Maple", None)

    result, _ = await confirm(
        shown.digest,
        live(SYNCED, TAB_TWO),
        live(ARRANGED, TAB_TWO),
        repo=repo,
        before_post=rebind_maple,
    )
    assert (result.kind, result.code) == ("written", None), result.message
    assert NEW_KEY in await pinecone(repo)
    assert (await consent(repo))["tab_rev"] == 1


async def test_a_recreated_tab_in_the_read_back_leaves_rebinds_and_consent_unsaved() -> None:
    repo = await planned_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    result, _ = await confirm(
        shown.digest, live(SYNCED, TAB_TWO), recreated(live(ARRANGED, TAB_TWO)), repo=repo
    )
    assert (result.kind, result.code) == ("unknown", "unverified")  # the read-back's own check
    assert OLD_KEY in await pinecone(repo)
    assert await consent(repo) is None


async def test_ordering_unverified_saves_no_consent() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)

    async def admin_confirm() -> None:
        await confirm_entry(repo, "Pinecone", NEW_KEY, "1")

    result, _ = await confirm(
        shown.digest,
        live(SYNCED, TAB_TWO),
        live(ARRANGED, TAB_TWO),
        repo=repo,
        before_post=admin_confirm,
    )
    assert (result.kind, result.code) == ("written", "ordering_unverified")
    assert result.ok  # keyed on the code, not on ok
    assert await consent(repo) is None


async def test_a_tab_arranged_since_the_preview_saves_no_consent() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    result, writer = await confirm(shown.digest, live(ARRANGED, TAB_TWO), repo=repo)
    assert (result.kind, result.code, writer.writes) == ("up_to_date", None, [])
    assert await consent(repo) is None


async def test_a_bind_at_the_rebinds_update_leaves_rebinds_and_consent_unsaved() -> None:
    """Consent is saved in the rebinds' own update (TO-F2b): a rebind of the tab
    landing just before it voids both, and the result is "ordering unverified"."""
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    real = repo.put_if
    armed = True

    async def put_if(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        nonlocal armed
        if armed and doc_id == TAB_BINDINGS and CONSENT in doc:  # the rebinds' update
            armed = False
            await bind_tab(repo, "Pinecone", None)
            await bind_tab(repo, "Pinecone", ONE.team_key)
        await real(collection, doc_id, doc, version)

    repo.put_if = put_if  # type: ignore[method-assign]
    result, writer = await confirm(
        shown.digest, live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo
    )
    assert (result.kind, result.code) == ("written", "ordering_unverified")
    assert result.message.endswith("Open Tidy my tab again.")
    assert len(writer.writes) == 1
    assert await pinecone(repo) == {}  # dropped by the rebind; the rebinds never landed
    assert await consent(repo) is None


# ---------------------------------------------------------------- "Keep in order", no edits


async def test_keep_in_order_saves_consent_with_no_google_write() -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    assert shown.update.plan.edits == ()
    assert shown.digest is not None
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code, result.attempted) == ("up_to_date", None, 0)
    assert result.message == "Pinecone is in order. The app will keep it in order."
    assert (await consent(repo))["tab_rev"] == 1
    assert await holds(repo, live(ARRANGED, TAB_TWO))


async def test_keep_in_order_needs_the_previewed_digest_and_an_arranged_tab() -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    for digest, read in (
        ("not-the-preview", live(ARRANGED, TAB_TWO)),
        (shown.digest, live(PERMUTED, TAB_TWO)),  # out of order now
    ):
        result = await keep(digest, read, repo)
        assert (result.kind, result.code) == ("refused", "tab_changed")
        assert result.message == (
            "Nothing was saved: the tab or your roster changed since the preview. "
            "Check the new preview."
        )
    assert await consent(repo) is None


async def test_consent_is_void_for_a_recreated_tab_another_sheet_or_a_rebind() -> None:
    repo = await kept_repo()
    assert await holds(repo, live(ARRANGED, TAB_TWO))
    assert not await holds(repo, recreated(live(ARRANGED, TAB_TWO)))
    assert not await holds(repo, live(ARRANGED, TAB_TWO), OTHER_SHEET)
    assert not await consent_holds(repo, SHEET, live(ARRANGED, TAB_TWO), "Pinecone", TWO.team_key)

    await bind_tab(repo, "Pinecone", None)  # unbind and rebind the same team
    await bind_tab(repo, "Pinecone", ONE.team_key)
    assert not await holds(repo, live(ARRANGED, TAB_TWO))
    assert not (await preview(live(ARRANGED, TAB_TWO), repo)).consent


async def test_an_old_zero_edit_confirm_cannot_restore_void_consent() -> None:
    repo = await bound_repo()
    old = (await preview(live(ARRANGED, TAB_TWO), repo)).digest
    for void in ("recreated", "other_sheet", "rebound"):
        repo = await bound_repo()
        read, sheet = live(ARRANGED, TAB_TWO), SHEET
        if void == "recreated":
            read = recreated(read)
        elif void == "other_sheet":
            sheet = OTHER_SHEET
        else:
            await bind_tab(repo, "Pinecone", None)
            await bind_tab(repo, "Pinecone", ONE.team_key)
        result = await keep(old, read, repo, sheet)
        assert (result.kind, result.code) == ("refused", "tab_changed"), void
        assert await consent(repo) is None, void


async def test_keep_in_order_refuses_while_an_attempt_is_unresolved() -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    now = Clock().now()
    await repo.put(
        WRITE_ATTEMPTS, "a1", {"at": now, "deadline": now + 60, "source": "auto", "cells": 4}
    )
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("refused", "earlier_unknown")
    assert result.message == "Nothing was saved: an earlier write's outcome isn't known yet."
    assert await consent(repo) is None


async def test_keep_in_order_refuses_an_attempt_that_appears_during_its_fresh_read() -> None:
    """TO-R4 finding 4: the blocker is checked again after the fresh plan."""
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    now = Clock().now()

    class AttemptDuringRead(Reads):
        async def fetch(self) -> Any:
            await repo.put(
                WRITE_ATTEMPTS,
                "a1",
                {"at": now, "deadline": now + 60, "source": "auto", "cells": 4, "kind": "arrange"},
            )
            return await super().fetch()

    result = await keep_in_order(
        repo,
        Clock(),
        AttemptDuringRead(live(ARRANGED, TAB_TWO)),
        await snapshot(),
        SHEET,
        shown.digest or "",
        shown.update.consent_rev,
    )
    assert (result.kind, result.code) == ("refused", "earlier_unknown")
    assert await consent(repo) is None
    assert set(await repo.all(WRITE_ATTEMPTS)) == {"a1"}


async def test_keep_in_order_refuses_a_plan_with_a_problem_or_refusal() -> None:
    repo = InMemoryRepository()  # nothing bound
    result = await keep("x", live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("refused", "problem_unbound")
    repo = await bound_repo()
    typo = replace(ARRANGED, players=[s.Player("Nobody, Zed", "C", "TB", 5_000_000)])
    result = await keep("x", live(typo, TAB_TWO), repo)
    assert (result.kind, result.code) == ("refused", "refusal")
    assert result.message == (
        "Nothing was saved: Row 7 needs a match: confirm it in Admin, or drop it on Update my tab"
    )
    assert await consent(repo) is None


async def test_keep_in_order_on_an_unreadable_sheet_saves_nothing() -> None:
    repo = await bound_repo()
    result = await keep_in_order(
        repo, Clock(), Reads(LeagueSheetError("no access")), await snapshot(), SHEET, "x", 0
    )
    assert (result.kind, result.code) == ("unreadable", "sheet_unreadable")
    assert result.message == "Nothing was saved: the sheet couldn't be read (no access)."
    assert await consent(repo) is None


async def test_the_preview_gives_no_digest_without_a_plan_or_an_identity() -> None:
    shown = await preview(live(ARRANGED, TAB_TWO), InMemoryRepository())  # nothing bound
    assert (shown.digest, shown.problem_code) == (None, "problem_unbound")
    repo = await bound_repo()
    shown = await preview(recreated(live(ARRANGED, TAB_TWO), None), repo)  # no Google tab ID
    assert (shown.digest, shown.problem_code) == (None, "problem_identity")
    assert shown.problem == (
        "Your tab's binding or its Google tab ID can't be confirmed. Read the sheet again (Admin)."
    )


# ---------------------------------------------------------------- one snapshot, every final key


ADA_KEY = row_key("Ada Knight", "C")  # Ada's row key, the same after the arrange: no rebind


async def interleaved(at: str) -> Interleaved:
    repo = Interleaved(at)
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    return repo


async def confirm_at_ada(repo: InMemoryRepository, player_id: str) -> None:
    await confirm_entry(repo, "Pinecone", ADA_KEY, player_id)


async def test_a_confirm_just_after_the_plans_one_read_is_caught_before_sending() -> None:
    """F2 probe 1: the plan and the rebinds' expectations are one read, so a confirm
    landing right after it is caught: by the last check before sending (SR-R1 F1)."""
    repo = await interleaved("read")
    shown = await preview(live(SYNCED, TAB_TWO), repo)

    async def owner_confirms() -> None:
        await confirm_at_ada(repo, "3")

    repo.between = owner_confirms
    result, writer = await confirm(shown.digest, live(SYNCED, TAB_TWO), repo=repo)
    assert repo.between is None  # it ran, after the plan's read
    assert (result.kind, result.code) == ("refused", "tab_changed"), result.message
    assert writer.writes == []
    bound = await pinecone(repo)
    assert bound == {ADA_KEY: {"player_id": "3", "how": "confirmed"}}  # it stands, alone
    assert await consent(repo) is None


async def test_a_rebind_just_after_the_plans_one_read_writes_nothing() -> None:
    repo = await interleaved("read")
    shown = await preview(live(SYNCED, TAB_TWO), repo)

    async def rebinds() -> None:
        await bind_tab(repo, "Pinecone", None)
        await bind_tab(repo, "Pinecone", ONE.team_key)

    repo.between = rebinds
    result, writer = await confirm(shown.digest, live(SYNCED, TAB_TWO), repo=repo)
    assert repo.between is None
    assert (result.kind, result.code) == ("refused", "tab_changed")
    assert writer.writes == []
    assert await consent(repo) is None


@pytest.mark.parametrize(("player_id", "code"), [("2", "ordering_unverified"), ("1", None)])
async def test_a_confirm_at_a_final_key_needing_no_rebind_is_checked(
    player_id: str, code: str | None
) -> None:
    """F2 probe 2: a move-only arrange has zero rebinds; during its write the owner
    confirms Ada's unchanged key. Another player there is "ordering unverified";
    Ada herself, the planned player, ``confirmed``, is not."""
    repo = await bound_repo()
    shown = await preview(live(PERMUTED, TAB_TWO), repo)
    assert shown.update.plan.rebinds == ()

    async def admin_confirm() -> None:
        await confirm_at_ada(repo, player_id)

    result, writer = await confirm(
        shown.digest,
        live(PERMUTED, TAB_TWO),
        live(ARRANGED, TAB_TWO),
        repo=repo,
        before_post=admin_confirm,
    )
    assert (result.kind, result.code) == ("written", code), result.message
    assert len(writer.writes) == 1
    assert (await pinecone(repo))[ADA_KEY] == {"player_id": player_id, "how": "confirmed"}
    assert (await consent(repo) is None) == (code is not None)


async def test_storage_failing_at_the_rebinds_update_saves_no_consent() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    real = repo.put_if

    async def put_if(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        if doc_id == TAB_BINDINGS and CONSENT in doc:
            raise RepositoryError("project fha-prod refused", detail="HTTP 503")
        await real(collection, doc_id, doc, version)

    repo.put_if = put_if  # type: ignore[method-assign]
    result, writer = await confirm(
        shown.digest, live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo
    )
    assert (result.kind, result.code) == ("unknown", "unverified")
    assert len(writer.writes) == 1
    assert await pinecone(repo) == {}
    assert await consent(repo) is None


async def test_keep_in_order_checks_and_saves_consent_in_one_write() -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    puts: list[Any] = []
    real = repo.put_if

    async def put_if(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        if doc_id == TAB_BINDINGS:
            puts.append(doc)
        await real(collection, doc_id, doc, version)

    repo.put_if = put_if  # type: ignore[method-assign]
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("up_to_date", None), result.message
    [saved] = puts  # one put of the bindings: consent (the race test below pins that
    # it is the final-key check's own update)
    assert saved[CONSENT]["tab_rev"] == 1
    assert saved["rows"].get("Pinecone", {}) == {}  # no automatic match saved either


@pytest.mark.parametrize("change", ["confirm", "rebind"])
async def test_a_change_landing_before_keep_in_orders_update_voids_the_save(change: str) -> None:
    """The plan's one snapshot is checked inside the update that saves consent: a
    confirm or a rebind landing just before it loses the race for consent."""
    repo = await interleaved("write")
    shown = await preview(live(ARRANGED, TAB_TWO), repo)

    async def lands() -> None:
        if change == "confirm":
            await confirm_at_ada(repo, "2")
        else:
            await bind_tab(repo, "Pinecone", None)
            await bind_tab(repo, "Pinecone", ONE.team_key)

    repo.between = lands
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert repo.between is None
    assert (result.kind, result.code) == ("refused", "ordering_unverified")
    assert result.message == f"Nothing was saved: {CHANGED}"
    assert await consent(repo) is None
    if change == "confirm":
        assert await pinecone(repo) == {ADA_KEY: {"player_id": "2", "how": "confirmed"}}


async def test_storage_failing_at_keep_in_orders_update_saves_nothing() -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    real = repo.put_if

    async def put_if(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        if doc_id == TAB_BINDINGS:
            raise RepositoryError("project fha-prod refused", detail="HTTP 503")
        await real(collection, doc_id, doc, version)

    repo.put_if = put_if  # type: ignore[method-assign]
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("unreadable", "storage_failed")
    assert await consent(repo) is None


async def test_storage_failing_while_keep_in_order_plans_saves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)

    async def failing(*args: Any) -> Any:
        raise RepositoryError("project fha-prod refused", detail="HTTP 503")

    monkeypatch.setattr(sheet_arrange, "load_bindings", failing)
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("unreadable", "storage_failed")
    assert await consent(repo) is None


# ---------------------------------------------------------------- withdrawal


async def test_withdrawal_clears_consent() -> None:
    repo = await kept_repo()
    assert await withdraw_consent(repo)
    assert await consent(repo) is None
    assert not await holds(repo, live(ARRANGED, TAB_TWO))
    assert (await repo.get(COLLECTION, TAB_BINDINGS))["entries"] == {
        "Pinecone": ONE.team_key,
        "Maple": TWO.team_key,
    }
    assert not await withdraw_consent(repo)  # nothing to withdraw


async def test_withdrawal_bumps_consent_rev_and_with_consent_the_generation() -> None:
    repo = await kept_repo()
    assert await withdraw_consent(repo)
    doc = await repo.get(COLLECTION, TAB_BINDINGS)
    assert doc[CONSENT_REV] == 1
    assert await repo.get(COLLECTION, GENERATION) == {"gen": 1}
    # nothing stored: consent_rev still moves on (a first consent in flight stays
    # off), the generation doesn't (no automatic arrange can be in flight)
    assert not await withdraw_consent(repo)
    assert (await repo.get(COLLECTION, TAB_BINDINGS))[CONSENT_REV] == 2
    assert await repo.get(COLLECTION, GENERATION) == {"gen": 1}
    assert not await withdraw_consent(InMemoryRepository())  # no bindings: nothing written


async def test_withdrawal_leaves_a_claims_owner_and_deadline_alone() -> None:
    repo = await kept_repo()
    claim = {"gen": 4, "owner": "a1", "deadline": Clock().now() + 60}
    await repo.put(COLLECTION, GENERATION, claim)
    assert await withdraw_consent(repo)
    assert await repo.get(COLLECTION, GENERATION) == {**claim, "gen": 5}


async def test_a_failed_generation_bump_still_withdraws(caplog: pytest.LogCaptureFixture) -> None:
    repo = await kept_repo()
    real = repo.get_versioned

    async def get_versioned(collection: str, doc_id: str) -> Any:
        if doc_id == GENERATION:
            raise RepositoryError("project fha-prod refused", detail="HTTP 503")
        return await real(collection, doc_id)

    repo.get_versioned = get_versioned  # type: ignore[method-assign]
    assert await withdraw_consent(repo)
    assert await consent(repo) is None
    assert "the write generation couldn't be moved (RepositoryError)" in caplog.text


async def test_a_withdrawal_during_a_tidy_write_leaves_consent_off() -> None:
    """TO-R4 finding 1: consent active, the owner turns it off after the batch is
    sent and before the rebinds settle: the rebinds settle, consent stays off."""
    repo = await kept_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    assert shown.consent

    class ThenWithdraw(FakeLeagueSheetWriter):
        async def write(self, tab: Any, edits: Any, **kwargs: Any) -> None:
            await super().write(tab, edits, **kwargs)
            assert await withdraw_consent(repo)

    writer = ThenWithdraw()
    result = await confirm_tidy(
        repo,
        Clock(),
        Reads(live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO)),
        writer,
        await snapshot(),
        SHEET,
        shown.digest or "",
        shown.update.consent_rev,
    )
    assert (result.kind, result.code, result.applied) == ("written", "consent_withdrawn", "yes")
    assert result.message.endswith(f"{WITHDRAWN}.")
    assert len(writer.writes) == 1
    bound = await pinecone(repo)  # the rebinds settled
    assert OLD_KEY not in bound
    assert bound[NEW_KEY]["player_id"] == "2"
    assert await consent(repo) is None
    assert not await holds(repo, live(ARRANGED, TAB_TWO))


async def test_a_withdrawal_before_keep_in_orders_update_leaves_consent_off() -> None:
    repo = await interleaved("write")
    shown = await preview(live(ARRANGED, TAB_TWO), repo)

    async def withdraw() -> None:
        await withdraw_consent(repo)

    repo.between = withdraw
    result = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo)
    assert repo.between is None
    assert (result.kind, result.code) == ("refused", "consent_withdrawn")
    assert result.message == f"Nothing was saved: {WITHDRAWN}."
    assert await consent(repo) is None


class WithdrawDuringRead(Reads):
    """The owner turns consent off while the confirm's fresh sheet read is in flight
    (its first fetch), before the bindings snapshot taken after it."""

    def __init__(self, repo: InMemoryRepository, *sheets: Any) -> None:
        super().__init__(*sheets)
        self.repo, self.fired = repo, False

    async def fetch(self) -> Any:
        if not self.fired:
            self.fired = True
            await withdraw_consent(self.repo)
        return await super().fetch()


async def test_a_withdrawal_during_a_first_tidy_confirms_fresh_read_leaves_consent_off() -> None:
    """TO-R5 finding 1: no consent yet; the owner's "off" lands during the confirm's
    fresh read. The preview's revision is the one checked, so the write and its
    rebinds land and consent stays off."""
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    assert not shown.consent
    reads = WithdrawDuringRead(repo, live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO))
    writer = FakeLeagueSheetWriter()
    result = await confirm_tidy(
        repo,
        Clock(),
        reads,
        writer,
        await snapshot(),
        SHEET,
        shown.digest or "",
        shown.update.consent_rev,
    )
    assert reads.fired
    assert (result.kind, result.code, result.applied) == ("written", "consent_withdrawn", "yes")
    assert result.message.endswith(f"{WITHDRAWN}.")
    assert len(writer.writes) == 1
    bound = await pinecone(repo)  # the rebinds settled
    assert OLD_KEY not in bound
    assert bound[NEW_KEY]["player_id"] == "2"
    assert await consent(repo) is None


async def test_a_withdrawal_during_keep_in_orders_fresh_read_saves_nothing() -> None:
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    reads = WithdrawDuringRead(repo, live(ARRANGED, TAB_TWO))
    result = await keep_in_order(
        repo, Clock(), reads, await snapshot(), SHEET, shown.digest or "", shown.update.consent_rev
    )
    assert reads.fired
    assert (result.kind, result.code) == ("refused", "consent_withdrawn")
    assert result.message == f"Nothing was saved: {WITHDRAWN}."
    assert await consent(repo) is None


async def test_a_preview_reused_after_an_off_leaves_consent_off() -> None:
    """TO-R5 finding 1, the reviewer's case: one zero-edit preview, Keep turns
    consent on, the owner turns it off, the same preview's Keep again: still off."""
    repo = await bound_repo()
    shown = await preview(live(ARRANGED, TAB_TWO), repo)
    first = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo, rev=shown.update.consent_rev)
    assert (first.kind, first.code) == ("up_to_date", None), first.message
    assert await consent(repo) is not None
    assert await withdraw_consent(repo)
    again = await keep(shown.digest, live(ARRANGED, TAB_TWO), repo, rev=shown.update.consent_rev)
    assert (again.kind, again.code) == ("refused", "consent_withdrawn")
    assert await consent(repo) is None


# ---------------------------------------------------------------- binding_rev


async def test_bind_tab_counts_every_bind_and_unbind() -> None:
    repo = InMemoryRepository()
    assert await rev(repo) is None
    await bind_tab(repo, "Pinecone", ONE.team_key)
    assert await rev(repo) == 1
    await bind_tab(repo, "Pinecone", ONE.team_key)  # unchanged: no write, no count
    assert await rev(repo) == 1
    await bind_tab(repo, "Pinecone", None)
    assert await rev(repo) == 2
    await bind_tab(repo, "Pinecone", None)  # already unbound
    assert await rev(repo) == 2
    await bind_tab(repo, "Pinecone", TWO.team_key)
    assert await rev(repo) == 3


async def test_a_competing_bind_cannot_lose_an_increment() -> None:
    repo = await bound_repo()
    assert await rev(repo) == 2
    real = repo.put_if
    armed = True

    async def put_if(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        nonlocal armed
        if armed and doc_id == TAB_BINDINGS:  # another bind lands first
            armed = False
            await bind_tab(repo, "Maple", None)
        await real(collection, doc_id, doc, version)

    repo.put_if = put_if  # type: ignore[method-assign]
    await bind_tab(repo, "Pinecone", None)
    assert await rev(repo) == 4
    assert (await repo.get(COLLECTION, TAB_BINDINGS))["entries"] == {}


async def test_another_tabs_bind_keeps_consent_and_the_tabs_own_voids_it() -> None:
    repo = await kept_repo()
    await bind_tab(repo, "Maple", None)  # another tab: binding_rev moves, tab_rev doesn't
    assert await rev(repo) == 3
    assert await holds(repo, live(ARRANGED, TAB_TWO))
    await bind_tab(repo, "Pinecone", None)
    await bind_tab(repo, "Pinecone", ONE.team_key)  # the same team, a new tab_rev
    assert (await consent(repo))["tab_rev"] == 1  # stored, but void
    assert (await repo.get(COLLECTION, TAB_BINDINGS))["tab_rev"]["Pinecone"] == 5
    assert not await holds(repo, live(ARRANGED, TAB_TWO))


async def test_a_consent_record_from_before_tab_rev_never_holds() -> None:
    repo = await kept_repo()
    doc = await repo.get(COLLECTION, TAB_BINDINGS)
    old = {k: v for k, v in doc[CONSENT].items() if k != "tab_rev"} | {"binding_rev": 1}
    await repo.put(COLLECTION, TAB_BINDINGS, {**doc, CONSENT: old})
    assert not await holds(repo, live(ARRANGED, TAB_TWO))


# ---------------------------------------------------------------- the switch


async def test_with_arranging_off_every_entry_point_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = await bound_repo()
    digest = (await preview(live(SYNCED, TAB_TWO), repo)).digest
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)

    shown = await preview(live(SYNCED, TAB_TWO), repo)
    assert (shown.update, shown.digest) == (None, None)
    assert (shown.problem, shown.problem_code) == ("Ordering isn't enabled yet.", "arrange_off")
    result, writer = await confirm(
        digest, live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo
    )
    assert (result.kind, result.code, writer.writes) == ("refused", "arrange_off", [])
    assert result.message == "Nothing was written: ordering isn't enabled yet."
    result = await keep(digest, live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("refused", "arrange_off")
    assert await consent(repo) is None
    assert await repo.all(WRITE_ATTEMPTS) == {}


async def test_withdrawal_works_with_arranging_off(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = await kept_repo()
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)
    assert await withdraw_consent(repo)
    assert await consent(repo) is None
