"""Tidying the owner's tab and consent to keep it in order (plan
docs/plans/tab-order.md §0.5, §0.6; TO-4a): the signed preview, the confirm,
the zero-edit "Keep in order", consent's identities and its withdrawal, and
``binding_rev`` and the tab's ``tab_rev`` (§0.9)."""

from dataclasses import replace
from typing import Any

import pytest

from fha.services import sheet_arrange
from fha.services.league_sheet import (
    BINDING_REV,
    COLLECTION,
    TAB_BINDINGS,
    bind_tab,
    confirm_row,
)
from fha.services.sheet_tidy import (
    CONSENT,
    confirm_tidy,
    consent_holds,
    keep_in_order,
    preview_tidy,
    spreadsheet_hash,
    withdraw_consent,
)
from fha.services.sheet_update import WRITE_ATTEMPTS
from fha.sources.league_sheet.models import LeagueSheetError
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.memory import InMemoryRepository
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import current_binding
from tests.unit.services.test_league_sheet_service import ONE, TAB_TWO, TWO
from tests.unit.services.test_sheet_arrange_service import SYNCED
from tests.unit.services.test_sheet_arrange_write import ARRANGED, NEW_KEY, OLD_KEY, pinecone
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
):  # type: ignore[no-untyped-def]
    writer = FakeLeagueSheetWriter()
    result = await confirm_tidy(
        repo,
        Clock(),
        Reads(*reads),
        writer,
        await snapshot(),
        sheet,
        digest or "",
        before_post=before_post,
    )
    return result, writer


async def keep(digest: str | None, read: Any, repo: InMemoryRepository, sheet: str = SHEET) -> Any:
    return await keep_in_order(repo, Clock(), Reads(read), await snapshot(), sheet, digest or "")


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
    repo = await bound_repo()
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
        await confirm_row(repo, "Pinecone", NEW_KEY, "1", await current_binding(repo, "Pinecone"))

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


async def test_consent_lost_to_a_bind_after_the_write_is_reported() -> None:
    repo = await bound_repo()
    shown = await preview(live(SYNCED, TAB_TWO), repo)
    real = repo.put_if
    armed = True

    async def put_if(collection: str, doc_id: str, doc: Any, version: Any) -> None:
        nonlocal armed
        if armed and doc_id == TAB_BINDINGS and CONSENT in doc:  # consent's save
            armed = False
            await bind_tab(repo, "Pinecone", None)
            await bind_tab(repo, "Pinecone", ONE.team_key)
        await real(collection, doc_id, doc, version)

    repo.put_if = put_if  # type: ignore[method-assign]
    result, writer = await confirm(
        shown.digest, live(SYNCED, TAB_TWO), live(ARRANGED, TAB_TWO), repo=repo
    )
    assert (result.kind, result.code) == ("written", "consent_unsaved")
    assert result.message.endswith('"Keep in order" wasn\'t turned on: open Tidy my tab again.')
    assert len(writer.writes) == 1
    assert await pinecone(repo) == {}  # persisted, then dropped by the rebind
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


async def test_keep_in_order_refuses_a_plan_with_a_problem_or_refusal() -> None:
    repo = InMemoryRepository()  # nothing bound
    result = await keep("x", live(ARRANGED, TAB_TWO), repo)
    assert (result.kind, result.code) == ("refused", "problem_unbound")
    repo = await bound_repo()
    typo = replace(ARRANGED, players=[s.Player("Nobody, Zed", "C", "TB", 5_000_000)])
    result = await keep("x", live(typo, TAB_TWO), repo)
    assert (result.kind, result.code) == ("refused", "refusal")
    assert result.message == "Nothing was saved: Row 7 needs a match: confirm it in Admin"
    assert await consent(repo) is None


async def test_keep_in_order_on_an_unreadable_sheet_saves_nothing() -> None:
    repo = await bound_repo()
    result = await keep_in_order(
        repo, Clock(), Reads(LeagueSheetError("no access")), await snapshot(), SHEET, "x"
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
