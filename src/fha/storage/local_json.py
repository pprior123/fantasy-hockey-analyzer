"""``LocalJsonRepository``: the Repository in one local JSON file, for dev only (SPEC §10 M3).

It lets the app run locally against real data before any cloud setup. The
file lives under the gitignored ``private/``. Each operation reads the file
and writes it back whole, and each write atomically replaces it with an
owner-only (0600) file. It refuses to run on Vercel: production has no
persistent filesystem, and its state belongs in Firestore.

A document's version (``get_versioned``) is a hash of its content, so the
file's format is unchanged and two processes on one file still see each
other's writes. A document rewritten with the very same content keeps its
version; a compare-and-set that then succeeds is still right, because the
caller's change applies to exactly what it read. The check and the write
are not atomic across processes (no file lock): the contract is one
serialized writer for the whole file (the Repository docstring). Fine for a
dev and demo store, where Firestore's precondition is the real guarantee.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fha.storage.repository import (
    Document,
    RepositoryConflictError,
    RepositoryError,
    Version,
    check_batch,
    check_document,
    check_id,
)

Collections = dict[str, dict[str, Document]]
# The checkout's gitignored private/ (this file is src/fha/storage/local_json.py).
PRIVATE_DIR = Path(__file__).resolve().parents[3] / "private"


class LocalJsonRepository:
    def __init__(
        self,
        path: Path,
        environ: Mapping[str, str] = os.environ,
        *,
        private_dir: Path = PRIVATE_DIR,
    ) -> None:
        if environ.get("VERCEL"):
            raise RepositoryError("LocalJsonRepository is for dev only, not on Vercel")
        # The file holds the Yahoo token and the owner's data: only inside the
        # gitignored private/ directory, so it can't be committed by accident.
        if not path.resolve().is_relative_to(private_dir.resolve()):
            raise RepositoryError("the dev repository file must be inside the private/ directory")
        self.path = path

    async def get(self, collection: str, doc_id: str) -> Document | None:
        return self._read().get(check_id(collection, "collection"), {}).get(check_id(doc_id))

    async def get_versioned(self, collection: str, doc_id: str) -> tuple[Document | None, Version]:
        doc = await self.get(collection, doc_id)
        return doc, _version(doc)

    async def put(self, collection: str, doc_id: str, doc: Document) -> None:
        await self._put(collection, doc_id, doc, check=False, version=None)

    async def put_if(self, collection: str, doc_id: str, doc: Document, version: Version) -> None:
        await self._put(collection, doc_id, doc, check=True, version=version)

    async def _put(
        self, collection: str, doc_id: str, doc: Document, *, check: bool, version: Version
    ) -> None:
        stored = check_document(doc)
        name, key = check_id(collection, "collection"), check_id(doc_id)
        data = self._read()
        if check and _version(data.get(name, {}).get(key)) != version:
            raise RepositoryConflictError(f"{collection}/{doc_id} changed since it was read")
        data.setdefault(name, {})[key] = stored
        self._write(data)

    async def delete(self, collection: str, doc_id: str) -> None:
        name, key = check_id(collection, "collection"), check_id(doc_id)
        data = self._read()
        if key in data.get(name, {}):
            del data[name][key]
            self._write(data)

    async def all(self, collection: str) -> dict[str, Document]:
        return self._read().get(check_id(collection, "collection"), {})

    async def replace_all(self, collection: str, docs: Mapping[str, Document]) -> None:
        name, stored = check_id(collection, "collection"), check_batch(docs)
        data = self._read()
        data[name] = stored
        self._write(data)

    def _read(self) -> Collections:
        if not self.path.exists():
            return {}
        try:
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise RepositoryError(f"{self.path} is not valid JSON: {e}") from None
        if not isinstance(data, dict) or not all(isinstance(c, dict) for c in data.values()):
            raise RepositoryError(f"{self.path} is not a repository file")
        return data

    def _write(self, data: Collections) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.unlink(missing_ok=True)  # a leftover could be readable by others
        # O_EXCL: a new file, so the 0600 mode applies before any byte is written.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def _version(doc: Document | None) -> Version:
    if doc is None:
        return None
    text = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
