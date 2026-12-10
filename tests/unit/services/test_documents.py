"""``update_document``: a compare-and-set that re-applies the change on a conflict."""

from typing import Any

import pytest

from fha.services.documents import TRIES, update_document
from fha.storage.repository import RepositoryConflictError
from tests.unit.services.repos import CountingRepository


class Contended(CountingRepository):
    """Another writer gets in before each of our next ``competing`` conditional puts."""

    def __init__(self, competing: int) -> None:
        super().__init__()
        self.competing = competing

    async def put_if(self, collection: str, doc_id: str, doc: Any, version: Any) -> None:
        if self.competing:
            self.competing -= 1
            current = await self.get(collection, doc_id) or {}
            await self.put(collection, doc_id, current | {f"theirs{self.competing}": True})
        await super().put_if(collection, doc_id, doc, version)


def add_mine(seen: list[Any]) -> Any:
    def change(doc: Any) -> Any:
        seen.append(doc)
        return (doc or {}) | {"mine": 1}

    return change


async def test_the_change_is_applied_to_the_current_document_and_written() -> None:
    repo = Contended(0)
    await repo.put("c", "d", {"old": 1})
    seen: list[Any] = []
    assert await update_document(repo, "c", "d", add_mine(seen)) is True
    assert seen == [{"old": 1}]
    assert await repo.get("c", "d") == {"old": 1, "mine": 1}


async def test_a_missing_document_is_created() -> None:
    repo = Contended(0)
    seen: list[Any] = []
    assert await update_document(repo, "c", "d", add_mine(seen)) is True
    assert seen == [None]
    assert await repo.get("c", "d") == {"mine": 1}


@pytest.mark.parametrize("answer", ["none", "same"])
async def test_no_change_writes_nothing(answer: str) -> None:
    repo = Contended(0)
    await repo.put("c", "d", {"old": 1})
    writes = repo.writes
    assert (
        await update_document(repo, "c", "d", lambda doc: None if answer == "none" else doc)
        is False
    )
    assert repo.writes == writes


async def test_a_refused_change_writes_nothing() -> None:
    repo = Contended(0)

    def refuse(doc: Any) -> Any:
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        await update_document(repo, "c", "d", refuse)
    assert (repo.writes, await repo.get("c", "d")) == (0, None)


async def test_the_change_does_not_alias_the_stored_document() -> None:
    repo = Contended(0)
    await repo.put("c", "d", {"nested": {"a": 1}})

    def mutate_then_keep(doc: Any) -> Any:
        doc["nested"]["a"] = 2  # a change that edits its argument in place
        return doc

    assert await update_document(repo, "c", "d", mutate_then_keep) is True
    assert await repo.get("c", "d") == {"nested": {"a": 2}}


async def test_a_conflict_re_applies_the_change_on_the_fresh_document() -> None:
    repo = Contended(1)
    await repo.put("c", "d", {"old": 1})
    seen: list[Any] = []
    assert await update_document(repo, "c", "d", add_mine(seen)) is True
    assert seen == [{"old": 1}, {"old": 1, "theirs0": True}]
    assert await repo.get("c", "d") == {"old": 1, "theirs0": True, "mine": 1}


async def test_conflicts_on_every_try_end_in_the_error_with_nothing_written() -> None:
    repo = Contended(TRIES)
    await repo.put("c", "d", {"old": 1})
    seen: list[Any] = []
    with pytest.raises(RepositoryConflictError, match=f"gave up after {TRIES}"):
        await update_document(repo, "c", "d", add_mine(seen))
    assert len(seen) == TRIES
    stored = await repo.get("c", "d")
    assert stored is not None
    assert "mine" not in stored
    assert stored == {"old": 1} | {f"theirs{i}": True for i in range(TRIES)}


async def test_the_last_try_can_still_succeed() -> None:
    repo = Contended(TRIES - 1)
    seen: list[Any] = []
    assert await update_document(repo, "c", "d", add_mine(seen)) is True
    assert len(seen) == TRIES
    stored = await repo.get("c", "d")
    assert stored is not None
    assert stored["mine"] == 1
