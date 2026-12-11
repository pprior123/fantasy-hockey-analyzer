"""The automatic arrange through the app (plan docs/plans/tab-order.md §0.7;
TO-5): the banner and the Admin log for an ordering write, keyed on the result
code, and the Tidy confirm's outcome kept when its attempt couldn't be cleared."""

import asyncio
import re
from html import unescape
from typing import Any

import pytest

from fha.services import sheet_arrange
from fha.services.sheet_auto import AUTO_LOG, REASONS, AutoUpdate, _record_log, log_entries
from fha.services.sheet_update import WRITE_ATTEMPTS
from fha.web.routes import sheet_update as sheet_update_routes
from tests.unit.league_sheet import sheets as s
from tests.unit.web.helpers import T0
from tests.unit.web.test_screens import client
from tests.unit.web.test_sheet_auto_page import AUTO, ORIGIN, browser, selective_storage, trigger
from tests.unit.web.test_sheet_tidy_page import (
    HIDDEN,
    PAGE,
    SHEET_ID,
    clean,
    confirm,
    kept,
    live,
    tidy_tab,
)
from tests.unit.web.test_sheet_update_page import mine_tab, writable


@pytest.fixture(autouse=True)
def arranging_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", True)


def test_a_kept_tab_put_out_of_order_is_ordered_by_the_next_check() -> None:
    svc, _ = kept()
    sheet = svc.sheet
    assert sheet is not None
    sheet.tabs = list(s.grid(tidy_tab(swapped=True, below=[HIDDEN])))  # type: ignore[attr-defined]
    c = browser(svc)
    response = c.post(AUTO, data={"fetched_at": trigger(c.get("/players").text)}, headers=ORIGIN)
    text = unescape(response.text)
    assert "Ordered your tab: 2 rows moved" in text
    assert 'class="admin-flash good"' in text
    assert sheet.writes == 1  # type: ignore[attr-defined]
    [entry] = asyncio.run(log_entries(svc.repo))
    assert (entry.kind, entry.outcome, entry.code, entry.moved) == ("arrange", "written", None, 2)
    admin = unescape(c.get("/admin").text)
    assert "ordering write" in admin
    assert "2 rows moved" in admin
    clean(text)
    clean(admin)


def fake_result(monkeypatch: pytest.MonkeyPatch, result: AutoUpdate) -> dict[str, Any]:
    """The route's automatic check answers ``result``; returns the arguments it got."""
    seen: dict[str, Any] = {}

    async def answer(*args: Any, **kwargs: Any) -> AutoUpdate:
        seen.update(kwargs)
        return result

    monkeypatch.setattr(sheet_update_routes, "auto_update", answer)
    return seen


@pytest.mark.parametrize(
    ("result", "says", "good"),
    [
        (
            AutoUpdate(T0, "written", None, "", kind="arrange", moved=1, cells=8),
            "Ordered your tab: 1 row moved (8 cells).",
            True,
        ),
        (
            AutoUpdate(T0, "written", None, "", kind="arrange", moved=0, cells=3),
            "Tidied your tab (3 cells).",  # tidy-only: no player's row changed
            True,
        ),
        (
            AutoUpdate(T0, "skipped", "consent_off", REASONS["consent_off"], kind="arrange"),
            "Your tab wasn't ordered automatically: Keep my tab in order was switched off "
            "or no longer holds for your tab.",
            False,
        ),
        (
            AutoUpdate(
                T0,
                "written",
                "ordering_unverified",
                REASONS["ordering_unverified"],
                kind="arrange",
                moved=1,
                cells=8,
            ),
            "Your tab: the order was written but not confirmed: a row's binding changed",
            False,
        ),
        (
            AutoUpdate(T0, "skipped", "refusal", "Row 12 needs a match", kind="arrange"),
            "Your tab wasn't ordered automatically: Row 12 needs a match.",
            False,
        ),
        (
            AutoUpdate(T0, "unknown", "lost_answer", REASONS["lost_answer"], kind="arrange"),
            "The automatic ordering of your tab may not have gone through",
            False,
        ),
    ],
)
def test_the_banner_keys_on_the_arrange_code_never_on_the_outcome_alone(
    result: AutoUpdate, says: str, good: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, _ = writable(mine_tab())
    svc.spreadsheet_id = SHEET_ID
    seen = fake_result(monkeypatch, result)
    response = browser(svc).post(AUTO, data={"fetched_at": T0}, headers=ORIGIN)
    text = unescape(response.text)
    assert says in text
    assert "Your tab was updated" not in text
    if not result.moved:
        assert "moved" not in text  # a tidy-only write never says "0 rows moved"
    assert ('class="admin-flash good"' in text) is good
    assert seen["spreadsheet_id"] == SHEET_ID  # the route passes LEAGUE_SHEET_ID through
    assert SHEET_ID not in text


def test_the_admin_log_marks_ordering_writes_and_says_unconfirmed_ones() -> None:
    svc, _ = writable(mine_tab())
    c = browser(svc)
    asyncio.run(
        _record_log(
            svc.repo,
            AutoUpdate(
                T0 - 2,
                "written",
                "ordering_unverified",
                REASONS["ordering_unverified"],
                kind="arrange",
                moved=3,
            ),
        )
    )
    asyncio.run(_record_log(svc.repo, AutoUpdate(T0 - 1, "skipped", "guard", REASONS["guard"])))
    admin = unescape(c.get("/admin").text)
    ordering = admin.split(REASONS["guard"], 1)[1]
    assert "ordering write" in ordering
    assert "the order was written but not confirmed" in ordering
    assert "rows moved" not in admin  # only a full success counts its moves
    assert admin.count("ordering write") == 1


def test_an_uncleared_tidy_confirm_keeps_its_outcome_as_an_ordering_write() -> None:
    svc, sheet = live(tidy_tab())
    repo = selective_storage(svc)
    repo.fail_delete = WRITE_ATTEMPTS
    c = client(svc)
    after = confirm(c, c.get(PAGE).text)
    assert after.status_code == 200
    assert sheet.writes == 1
    [attempt_id] = asyncio.run(repo.all(WRITE_ATTEMPTS))
    saved = asyncio.run(repo.get(AUTO_LOG, f"attempt-{attempt_id}"))
    assert saved is not None
    assert (saved["outcome"], saved["source"], saved["kind"], saved["code"]) == (
        "written",
        "manual",
        "arrange",
        None,
    )
    assert saved["moved"] == 2


def test_the_admin_log_says_a_tidy_only_write_and_a_consent_off_skip() -> None:
    """The owner's wording, through the log: a written arrange that moved no
    player's row was a tidy; consent-off says why nothing was ordered."""
    svc, _ = writable(mine_tab())
    c = browser(svc)
    tidied = AutoUpdate(T0 - 2, "written", None, "", kind="arrange", moved=0, cells=3)
    asyncio.run(_record_log(svc.repo, tidied))
    off = AutoUpdate(T0 - 1, "skipped", "consent_off", REASONS["consent_off"], kind="arrange")
    asyncio.run(_record_log(svc.repo, off))
    shown = " ".join(re.sub(r"<[^>]+>", " ", unescape(c.get("/admin").text)).split())
    assert "Written just now · ordering write · Tidied your tab (3 cells)" in shown
    assert (
        "Skipped just now · ordering write · "
        "Keep my tab in order was switched off or no longer holds for your tab"
    ) in shown
    assert "rows moved" not in shown
