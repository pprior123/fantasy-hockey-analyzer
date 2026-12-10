"""``InMemoryRepository``: the Repository for tests (SPEC §3)."""

from __future__ import annotations

import copy
from collections.abc import Mapping

from fha.storage.repository import (
    Document,
    RepositoryConflictError,
    Version,
    check_batch,
    check_document,
    check_id,
)


class InMemoryRepository:
    """Documents in a dict. Stores and returns copies, so callers can't alias state.

    A document's version is a counter that every write and delete of it bumps,
    and that a delete keeps, so a document deleted and created again has a new
    version. ``get_versioned`` and ``put_if`` go through ``get`` and ``put``, so
    a test double that overrides those sees the conditional calls too.
    """

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, Document]] = {}
        self.versions: dict[tuple[str, str], int] = {}

    async def get(self, collection: str, doc_id: str) -> Document | None:
        doc = self.collections.get(check_id(collection, "collection"), {}).get(check_id(doc_id))
        return copy.deepcopy(doc)

    async def get_versioned(self, collection: str, doc_id: str) -> tuple[Document | None, Version]:
        doc = await self.get(collection, doc_id)
        return doc, self._version(collection, doc_id)

    async def put(self, collection: str, doc_id: str, doc: Document) -> None:
        stored = check_document(doc)
        name, key = check_id(collection, "collection"), check_id(doc_id)
        self.collections.setdefault(name, {})[key] = stored
        self._bump(name, key)

    async def put_if(self, collection: str, doc_id: str, doc: Document, version: Version) -> None:
        if self._version(collection, doc_id) != version:
            raise RepositoryConflictError(f"{collection}/{doc_id} changed since it was read")
        await self.put(collection, doc_id, doc)

    async def delete(self, collection: str, doc_id: str) -> None:
        name, key = check_id(collection, "collection"), check_id(doc_id)
        if self.collections.get(name, {}).pop(key, None) is not None:
            self._bump(name, key)

    async def all(self, collection: str) -> dict[str, Document]:
        return copy.deepcopy(self.collections.get(check_id(collection, "collection"), {}))

    async def replace_all(self, collection: str, docs: Mapping[str, Document]) -> None:
        name, stored = check_id(collection, "collection"), check_batch(docs)
        for key in {*self.collections.get(name, {}), *stored}:
            self._bump(name, key)
        self.collections[name] = stored

    def _version(self, collection: str, doc_id: str) -> Version:
        name, key = check_id(collection, "collection"), check_id(doc_id)
        if key not in self.collections.get(name, {}):
            return None
        return str(self.versions.get((name, key), 0))  # 0: stored without a write

    def _bump(self, name: str, key: str) -> None:
        self.versions[(name, key)] = self.versions.get((name, key), 0) + 1
