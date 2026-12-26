"""Repositories that count what they're asked, for write-nothing assertions."""

from collections.abc import Awaitable, Callable
from typing import Any

from fha.services.league_sheet import (
    COLLECTION,
    ROWS,
    TAB_BINDINGS,
    TabBinding,
    confirm_row,
    load_bindings,
)
from fha.services.sheet_update import GENERATION
from fha.sources.league_sheet.writer import FakeLeagueSheetWriter
from fha.storage.memory import InMemoryRepository
from fha.storage.repository import Repository


class CountingRepository(InMemoryRepository):
    def __init__(self) -> None:
        super().__init__()
        self.writes = 0
        self.reads = 0

    async def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        self.reads += 1
        return await super().get(collection, doc_id)

    async def put(self, collection: str, doc_id: str, doc: dict[str, Any]) -> None:
        self.writes += 1
        await super().put(collection, doc_id, doc)

    async def replace_all(self, collection: str, docs: Any) -> None:
        self.writes += 1
        await super().replace_all(collection, docs)


async def put_rows(repo: Repository, rows: dict[str, dict[str, Any]]) -> None:
    """Store these row bindings (tab -> row key -> entry) in the bindings document,
    as a fixture: the tab bindings and their tab_rev stay."""
    doc = await repo.get(COLLECTION, TAB_BINDINGS) or {}
    await repo.put(COLLECTION, TAB_BINDINGS, {**doc, ROWS: rows})


async def stored_rows(repo: Repository) -> dict[str, Any]:
    """The bindings document's rows field ({} if none)."""
    return dict((await repo.get(COLLECTION, TAB_BINDINGS) or {}).get(ROWS, {}))


async def current_binding(repo: Repository, tab: str) -> TabBinding | None:
    """The tab's binding as stored now. Tests only: the app's writers carry the
    binding they validated under, never a fresh read (plan tab-order §0.9)."""
    return (await load_bindings(repo)).binding(tab)


async def confirm(repo: Repository, tab: str, key: str, player_id: str) -> None:
    """``confirm_row`` under the tab's binding and row entry as stored now (a validated
    report's, in the app)."""
    bound = await load_bindings(repo)
    seen = bound.rows.get(tab, {}).get(key)
    await confirm_row(repo, tab, key, player_id, bound.binding(tab), seen)


class BeforeLastCheck(FakeLeagueSheetWriter):
    """Runs ``hook`` when the write is handed over: after the caller's ``before_write``,
    before the last check ahead of sending."""

    def __init__(self, hook: Callable[[], Awaitable[None]]) -> None:
        super().__init__()
        self.hook = hook

    async def write(self, tab: Any, edits: Any, **kwargs: Any) -> None:
        await self.hook()
        await super().write(tab, edits, **kwargs)


class AfterClaim(InMemoryRepository):
    """Runs ``hook`` once, right after a write claims the generation (before its
    last check)."""

    def __init__(self) -> None:
        super().__init__()
        self.hook: Callable[[], Awaitable[None]] | None = None

    async def put_if(self, collection: str, doc_id: str, doc: Any, version: Any) -> None:
        await super().put_if(collection, doc_id, doc, version)
        claimed = (collection, doc_id) == (COLLECTION, GENERATION) and doc.get("owner")
        if claimed and self.hook is not None:
            hook, self.hook = self.hook, None
            await hook()
