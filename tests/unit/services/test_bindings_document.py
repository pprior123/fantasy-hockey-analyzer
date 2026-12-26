"""One bindings document (plan docs/plans/tab-order.md §0.9, TO-F2a): the rows
live beside the tab bindings, ``bind_tab`` drops a tab's rows in its own update,
every row writer carries the ``(team, tab_rev)`` it was validated under, and the
old ``row_bindings`` document is read until the first write migrates it."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from fha.domain.sheet_arrange import Binding, Rebind
from fha.services.free_agents import set_aav_override
from fha.services.league_sheet import (
    BINDING_CHANGED,
    COLLECTION,
    ROW_BINDINGS,
    ROWS,
    TAB_BINDINGS,
    TAB_REV,
    LeagueSheetServiceError,
    TabBinding,
    bind_tab,
    bind_written_rows,
    confirm_row,
    load_bindings,
    move_row_bindings,
    tab_reports,
)
from fha.services.sheet_update import prepare_update, write_update
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.memory import InMemoryRepository
from fha.storage.repository import RepositoryError
from tests.unit.services.repos import confirm, current_binding, stored_rows
from tests.unit.services.test_league_sheet_service import NO_ALIASES, ONE, TWO, Interleaved, sheet
from tests.unit.services.test_sheet_update_service import (
    AFTER,
    BEFORE,
    LOST,
    Clock,
    Reads,
    bound_repo,
    snapshot,
)

OET = "oetterger|G"
CONFIRMED = {"player_id": "3", "how": "confirmed"}


class Recording(InMemoryRepository):
    """Records every write by document ID (the in-memory ``put_if`` writes by ``put``)."""

    def __init__(self) -> None:
        super().__init__()
        self.written: list[str] = []

    async def put(self, collection: str, doc_id: str, doc: Any) -> None:
        self.written.append(doc_id)
        await super().put(collection, doc_id, doc)

    async def delete(self, collection: str, doc_id: str) -> None:
        self.written.append(doc_id)
        await super().delete(collection, doc_id)


LEGACY_ROWS = {
    "Pinecone": {OET: CONFIRMED},
    "Maple": {"dee hill|F": {"player_id": "11", "how": "confirmed"}},
}


async def legacy_repo() -> Recording:
    """Production as before TO-F2a: two bound tabs, no ``rows`` or ``tab_rev``, the
    rows in the old document."""
    repo = Recording()
    await repo.put(
        COLLECTION,
        TAB_BINDINGS,
        {"entries": {"Pinecone": ONE.team_key, "Maple": TWO.team_key}, "binding_rev": 2},
    )
    await repo.put(COLLECTION, ROW_BINDINGS, {"entries": LEGACY_ROWS})
    repo.written.clear()
    return repo


# ---------------------------------------------------------------- the migration


async def test_before_any_write_readers_take_the_legacy_rows_and_tab_rev_zero() -> None:
    repo = await legacy_repo()
    bindings = await load_bindings(repo)
    assert bindings.rows == LEGACY_ROWS
    assert bindings.binding("Pinecone") == TabBinding(ONE.team_key, 0)
    assert bindings.binding("Other") is None
    assert bindings.entries("Pinecone")[OET] == Binding("3", "confirmed")
    reports = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    assert [r.binding for r in reports] == [
        TabBinding(ONE.team_key, 0),
        TabBinding(TWO.team_key, 0),
    ]
    oet = next(m for m in reports[0].rows if m.key == OET)
    assert (oet.player_id, oet.how) == ("3", "confirmed")  # the legacy confirm stands


async def test_the_first_row_write_copies_the_legacy_rows_and_never_writes_the_old_document() -> (
    None
):
    repo = await legacy_repo()
    # a writer that read tab_rev 0 on the legacy document applies
    await confirm_row(repo, "Pinecone", "cy wall|F", "5", TabBinding(ONE.team_key, 0), None)
    rows = await stored_rows(repo)
    assert rows["Pinecone"] == {OET: CONFIRMED, "cy wall|F": {"player_id": "5", "how": "confirmed"}}
    assert rows["Maple"] == LEGACY_ROWS["Maple"]
    await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)  # saves its matches in rows
    await bind_tab(repo, "Maple", None)
    assert ROW_BINDINGS not in repo.written
    assert await repo.get(COLLECTION, ROW_BINDINGS) == {"entries": LEGACY_ROWS}  # kept


async def test_a_bind_before_any_row_write_keeps_the_other_tabs_legacy_rows() -> None:
    repo = await legacy_repo()
    await bind_tab(repo, "Maple", ONE.team_key.replace("1", "9"))
    doc = await repo.get(COLLECTION, TAB_BINDINGS)
    assert doc is not None
    assert doc[ROWS] == {"Pinecone": LEGACY_ROWS["Pinecone"]}  # Maple's went with its binding
    assert doc[TAB_REV] == {"Maple": 3}  # Pinecone's reads 0 still
    assert (await load_bindings(repo)).binding("Pinecone") == TabBinding(ONE.team_key, 0)
    assert repo.written == [TAB_BINDINGS]


class LegacyDown(InMemoryRepository):
    """The retired ``row_bindings`` document can't be read; every other one can."""

    async def get(self, collection: str, doc_id: str) -> Any:
        if (collection, doc_id) == (COLLECTION, ROW_BINDINGS):
            raise RepositoryError("legacy document unavailable")
        return await super().get(collection, doc_id)


async def test_once_migrated_every_bindings_write_works_with_the_legacy_document_down() -> None:
    """TO-R2 finding 2: the legacy document is read only for an unmigrated snapshot, so
    an Admin confirm, a rebind and a sync's written rows all go through without it."""
    repo = LegacyDown()
    await repo.put(COLLECTION, TAB_BINDINGS, {"entries": {}, ROWS: {}})  # migrated, nothing bound
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    await confirm(repo, "Pinecone", "cy wall|F", "5")
    await set_aav_override(repo, "3", 8_000_000)
    snap = await snapshot()
    update = await prepare_update(repo, snap, BEFORE, (9,))
    result = await write_update(
        repo, Clock(), Reads(BEFORE, AFTER), FakeLeagueSheetWriter(), snap, update.digest, (9,)
    )
    assert result.kind == "written", result.message
    rows = (await stored_rows(repo))["Pinecone"]
    assert rows["cy wall|F"] == {"player_id": "5", "how": "confirmed"}
    assert {"player_id": "3", "how": "written"} in rows.values()  # the sync's settlement
    assert await bind_written_rows(
        repo, "Pinecone", {"new|C": "7"}, await current_binding(repo, "Pinecone")
    )
    assert (await stored_rows(repo))["Pinecone"]["new|C"] == {"player_id": "7", "how": "written"}


async def test_a_migration_made_while_the_legacy_rows_are_read_is_kept_on_the_retry() -> None:
    """The first try meets no ``rows`` and reads the legacy document; meanwhile another
    writer migrates and adds a confirm. The retry finds ``rows`` and changes those,
    not the legacy copy, so the other writer's confirm stays."""
    repo = await legacy_repo()
    binding = TabBinding(ONE.team_key, 0)
    reading = repo.get

    async def get(collection: str, doc_id: str) -> Any:
        doc = await reading(collection, doc_id)
        if doc_id == ROW_BINDINGS and repo.get is get:
            repo.get = reading  # type: ignore[method-assign]
            await confirm_row(repo, "Maple", "ann ex|D", "8", TabBinding(TWO.team_key, 0), None)
        return doc

    repo.get = get  # type: ignore[method-assign]
    await confirm_row(repo, "Pinecone", "cy wall|F", "5", binding, None)
    rows = await stored_rows(repo)
    assert rows["Maple"] == {
        **LEGACY_ROWS["Maple"],
        "ann ex|D": {"player_id": "8", "how": "confirmed"},
    }
    assert rows["Pinecone"] == {OET: CONFIRMED, "cy wall|F": {"player_id": "5", "how": "confirmed"}}


async def test_a_missing_document_is_created_in_the_new_layout() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    assert await repo.get(COLLECTION, TAB_BINDINGS) == {
        "entries": {"Pinecone": ONE.team_key},
        "binding_rev": 1,
        TAB_REV: {"Pinecone": 1},
        ROWS: {},
    }


# ---------------------------------------------------------------- bind_tab


async def test_a_rebind_drops_only_that_tabs_rows_in_one_update() -> None:
    repo = Recording()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    await confirm(repo, "Pinecone", OET, "3")
    await confirm(repo, "Maple", "dee hill|F", "11")
    repo.written.clear()
    await bind_tab(repo, "Pinecone", None)
    assert repo.written == [TAB_BINDINGS]  # one write: binding, tab_rev and rows together
    assert await stored_rows(repo) == {
        "Maple": {"dee hill|F": {"player_id": "11", "how": "confirmed"}}
    }
    assert (await repo.get(COLLECTION, TAB_BINDINGS) or {})[TAB_REV] == {"Pinecone": 3, "Maple": 2}


async def test_an_unchanged_binding_writes_nothing_and_keeps_its_rows() -> None:
    repo = Recording()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await confirm(repo, "Pinecone", OET, "3")
    repo.written.clear()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    assert repo.written == []
    assert (await stored_rows(repo))["Pinecone"] == {OET: CONFIRMED}


async def test_a_confirm_made_after_a_rebind_survives() -> None:
    repo = InMemoryRepository()
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await confirm(repo, "Pinecone", OET, "3")
    await bind_tab(repo, "Pinecone", TWO.team_key)
    await confirm(repo, "Pinecone", OET, "12")  # validated under the new binding
    await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)  # no cleanup comes after
    assert (await stored_rows(repo))["Pinecone"][OET] == {"player_id": "12", "how": "confirmed"}


# ---------------------------------------------------------------- writers carry the binding


async def rebound(repo: InMemoryRepository, tab: str = "Pinecone") -> None:
    """Unbind the tab and bind it again to the same team: only its tab_rev moves."""
    team = (await load_bindings(repo)).tabs[tab]
    await bind_tab(repo, tab, None)
    await bind_tab(repo, tab, team)


async def test_a_confirm_validated_before_a_rebind_to_the_same_team_writes_nothing() -> None:
    repo = await bound_repo()
    validated = await current_binding(repo, "Pinecone")
    await rebound(repo)
    before = await repo.get(COLLECTION, TAB_BINDINGS)
    with pytest.raises(LeagueSheetServiceError, match=BINDING_CHANGED):
        await confirm_row(repo, "Pinecone", OET, "3", validated, None)
    assert await repo.get(COLLECTION, TAB_BINDINGS) == before
    with pytest.raises(LeagueSheetServiceError, match="isn't bound"):
        await confirm_row(repo, "Pinecone", OET, "3", None, None)


@pytest.mark.parametrize("change", ["unbound", "rebound"])
async def test_written_rows_on_an_unbound_or_rebound_tab_bind_nothing(change: str) -> None:
    repo = await bound_repo()
    planned = await current_binding(repo, "Pinecone")
    if change == "unbound":
        await bind_tab(repo, "Pinecone", None)
    else:
        await rebound(repo)
    before = await repo.get(COLLECTION, TAB_BINDINGS)
    assert not await bind_written_rows(repo, "Pinecone", {"new|C": "3"}, planned)
    assert await repo.get(COLLECTION, TAB_BINDINGS) == before


@pytest.mark.parametrize("writer", [None, FakeLeagueSheetWriter(LOST)], ids=["landed", "lost"])
async def test_a_sync_whose_tab_is_rebound_before_sending_binds_no_written_row(
    writer: Any,
) -> None:
    """The landed and lost-answer paths both reach ``bind_written_rows`` with the
    sync's planning binding: the rebind voids it, so no row is bound as written."""
    repo = await bound_repo()
    await set_aav_override(repo, "3", 8_000_000)
    snap = await snapshot()
    digest = (await prepare_update(repo, snap, BEFORE, (9,))).digest

    async def rebind() -> None:
        await rebound(repo)

    result = await write_update(
        repo,
        Clock(),
        Reads(BEFORE, AFTER),
        writer or FakeLeagueSheetWriter(),
        snap,
        digest,
        (9,),
        before_post=rebind,
    )
    assert result.kind == "written", result.message
    assert "written" not in repr(await stored_rows(repo))


async def test_a_sync_binds_its_written_rows_under_an_unchanged_binding() -> None:
    repo = await bound_repo()
    await set_aav_override(repo, "3", 8_000_000)
    snap = await snapshot()
    update = await prepare_update(repo, snap, BEFORE, (9,))
    assert update.binding == await current_binding(repo, "Pinecone")
    result = await write_update(
        repo, Clock(), Reads(BEFORE, AFTER), FakeLeagueSheetWriter(), snap, update.digest, (9,)
    )
    assert result.kind == "written", result.message
    assert {"player_id": "3", "how": "written"} in (await stored_rows(repo))["Pinecone"].values()


async def test_a_page_saves_nothing_for_a_tab_rebound_since_its_snapshot() -> None:
    repo = Interleaved("read")
    await bind_tab(repo, "Pinecone", ONE.team_key)
    await bind_tab(repo, "Maple", TWO.team_key)
    hook: Callable[[], Awaitable[None]] = lambda: rebound(repo)  # noqa: E731
    repo.between = hook
    reports = await tab_reports(repo, sheet(), [ONE, TWO], NO_ALIASES)
    assert repo.between is None  # the rebind ran after the page's read
    assert reports[0].binding == TabBinding(ONE.team_key, 1)
    rows = await stored_rows(repo)
    assert "Pinecone" not in rows  # matched under the old binding: not saved
    assert rows["Maple"]["dee hill|F"] == {"player_id": "11", "how": "auto:exact"}


async def test_rebinds_under_a_changed_binding_write_nothing_and_conflict() -> None:
    repo = await bound_repo()
    snapshot_binding = await current_binding(repo, "Pinecone")
    await rebound(repo)
    before = await repo.get(COLLECTION, TAB_BINDINGS)
    rebind = Rebind("2", "a old|G", "a new|G", "auto:exact")
    conflicts = await move_row_bindings(repo, "Pinecone", [rebind], {}, {}, snapshot_binding)
    assert conflicts == ("a old|G", "a new|G")
    assert await repo.get(COLLECTION, TAB_BINDINGS) == before
    assert await move_row_bindings(repo, "Pinecone", [rebind], {}, {}, None) != ()
