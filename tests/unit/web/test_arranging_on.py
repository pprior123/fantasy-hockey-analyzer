"""Arranging is on by default (plan docs/plans/tab-order.md §0.1, TO-6): with no
test patching the flag, Admin offers Tidy my tab and the switch; without the
sheet writer (``FHA_SHEET_WRITE`` unset) no arrange path, manual or automatic,
runs or writes. No autouse fixture here: these tests see the module's default."""

import asyncio
from html import unescape

from fha.services import sheet_arrange
from fha.services.sheet_auto import log_entries
from tests.unit.league_sheet import sheets as s
from tests.unit.web.test_screens import client
from tests.unit.web.test_sheet_auto_page import AUTO, ORIGIN, browser, trigger
from tests.unit.web.test_sheet_tidy_page import (
    HIDDEN,
    PAGE,
    consent,
    kept,
    live,
    tidy_tab,
    token_in,
)


def test_arranging_is_on_and_admin_offers_the_tidy_link_and_the_switch() -> None:
    assert sheet_arrange.ARRANGE_ENABLED is True
    svc, _ = live(tidy_tab())
    html = client(svc).get("/admin").text
    assert '<a class="btn secondary" href="/admin/sheet/tidy">Tidy my tab →</a>' in html
    assert "Ordering isn&#39;t enabled yet." not in client(svc).get(PAGE).text
    svc, c = kept()  # the Keep in order confirm itself runs on the default flag
    html = c.get("/admin").text
    assert 'Keep my tab in order: <strong class="good">on</strong>' in html
    assert 'action="/admin/sheet/tidy/consent"' in html


def test_without_the_sheet_writer_no_arrange_path_runs() -> None:
    svc, c = kept()
    sheet = svc.sheet
    assert sheet is not None
    writes = sheet.writes  # type: ignore[attr-defined]
    sheet.tabs = list(s.grid(tidy_tab(swapped=True, below=[HIDDEN])))  # type: ignore[attr-defined]
    svc.sheet_writer = None  # FHA_SHEET_WRITE unset (sheet_writer_from_env, test_context)
    c = browser(svc)
    admin = unescape(c.get("/admin").text)
    assert 'href="/admin/sheet/tidy"' not in admin
    assert "Tidy my tab needs the live sheet with writing on" in c.get(PAGE).text
    assert c.post(PAGE, data={"token": "x", "action": "tidy"}, headers=ORIGIN).status_code == 404
    assert trigger(c.get("/players").text) is None
    assert c.post(AUTO, data={"fetched_at": "0"}, headers=ORIGIN).status_code == 404
    assert sheet.writes == writes  # type: ignore[attr-defined]
    assert asyncio.run(log_entries(svc.repo)) == []
    assert consent(svc) is not None  # still stored: it just has nothing to act on

    # the shared writer gate covers Keep in order too: a validly signed Keep token,
    # previewed while writing was on, saves no consent once the writer is gone
    svc, arranged = live(tidy_tab(swapped=False, below=[HIDDEN]))
    c = client(svc)
    html = c.get(PAGE).text
    assert 'name="action" value="keep"' in html
    svc.sheet_writer = None
    keep = {"token": token_in(html), "action": "keep"}
    assert c.post(PAGE, data=keep, headers=ORIGIN).status_code == 404
    assert consent(svc) is None
    assert arranged.writes == 0
