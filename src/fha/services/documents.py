"""Updating a document that has competing writers: a compare-and-set with retries.

``update_document`` reads the document with its version, applies the
caller's change to what it read, and writes the result only if the document
is still that version (``Repository.put_if``). If another writer got there
first, it reads again and re-applies the change to the fresh document, a few
times, then gives up with ``RepositoryConflictError`` and writes nothing. So a
writer applies only its own change and never writes back a stale copy of
anyone else's (the league sheet's bindings; DECISIONS 2026-12-10).
"""

from __future__ import annotations

import copy
from collections.abc import Callable

from fha.storage.repository import Document, Repository, RepositoryConflictError

TRIES = 4
# The current document (None if there is none) in; the new document out, or
# None to write nothing. It may raise to refuse the change: nothing is written.
Change = Callable[[Document | None], Document | None]


async def update_document(
    repo: Repository, collection: str, doc_id: str, change: Change, *, tries: int = TRIES
) -> bool:
    """Apply ``change`` to the current document; True if it wrote, False if the
    change wanted no write (it returned None or the document unchanged)."""
    for _ in range(tries):
        doc, version = await repo.get_versioned(collection, doc_id)
        new = change(copy.deepcopy(doc))
        if new is None or new == doc:
            return False
        try:
            await repo.put_if(collection, doc_id, new, version)
        except RepositoryConflictError:
            continue  # someone else wrote it: re-read, re-apply
        return True
    raise RepositoryConflictError(f"{collection}/{doc_id} kept changing: gave up after {tries}")
