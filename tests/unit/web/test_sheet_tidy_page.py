"""Tidy my tab (plan docs/plans/tab-order.md §0.5, §0.6; TO-4b): the page, its
confirm, Admin's switch and the Update preview's ordering message."""

import asyncio
from typing import Any

import pytest
from itsdangerous import URLSafeTimedSerializer

from fha.domain.sheet_update import sheet_name
from fha.services import sheet_arrange
from fha.services.free_agents import set_aav_override
from fha.services.league_sheet import COLLECTION, TAB_BINDINGS, bind_tab, read_league_sheet
from fha.services.settings import SettingsError
from fha.services.sheet_auto import set_enabled
from fha.services.sheet_tidy import CONSENT
from fha.services.sheet_update import (
    BLOCKED,
    RELEASE_FAILED,
    WRITE_ATTEMPTS,
    WriteResult,
    _member,
)
from fha.sources.league_sheet.models import LeagueSheetError
from fha.sources.league_sheet.parse import parse_sheet
from fha.sources.league_sheet.source import FakeLeagueSheet
from fha.storage.repository import RepositoryError
from fha.web.context import Services
from fha.web.routes.sheet_tidy import KEEP_HINT, TIDY_SALT, outcome
from tests.unit.league_sheet import sheets as s
from tests.unit.web.helpers import SETTINGS, make_services
from tests.unit.web.test_screens import MINE, client
from tests.unit.web.test_sheet_auto_page import browser, trigger
from tests.unit.web.test_sheet_update_page import LiveSheet

SHEET_ID = "Qqspreadsheet-id-123"  # the configured LEAGUE_SHEET_ID, in these tests
RANK = {"C": 0, "LW": 1, "RW": 2, "D": 3, "G": 4}


@pytest.fixture(autouse=True)
def arranging_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", True)


def row_of(entry: Any, salary: int) -> s.Player:
    m = _member(entry.player, entry.in_ir_slot, {})
    return s.Player(sheet_name(m), m.position, m.team, salary)


def tidy_tab(*, swapped: bool = True, below: list[s.IRRow] | None = None) -> s.TeamTab:
    """My whole roster, tidy and in order, but with the first and last counted
    players swapped if ``swapped``; ``below``: rows after the IR block."""
    counted = [(e, 1_000_000 + 10_000 * i) for i, e in enumerate(MINE.roster) if not e.in_ir_slot]
    ir = [row_of(e, 500_000) for e in MINE.roster if e.in_ir_slot]

    def key(p: tuple[Any, int]) -> tuple[int, int]:
        pos = _member(p[0].player, False, {}).position.split(",")[0]
        return (RANK.get(pos, 5), -p[1])

    counted.sort(key=key)
    if swapped:
        counted[0], counted[-1] = counted[-1], counted[0]
    players: list[Any] = [row_of(e, sal) for e, sal in counted]
    rows = [s.IRRow("IR", r) for r in ir] + (below or [])
    return s.TeamTab("Mine", [*players, None], below=rows)


def live(tab: s.TeamTab) -> tuple[Services, LiveSheet]:
    svc = make_services()
    sheet = LiveSheet(tab)
    svc.sheet = sheet
    svc.sheet_writer = sheet
    svc.spreadsheet_id = SHEET_ID

    async def go() -> None:
        await read_league_sheet(svc.repo, sheet, svc.clock)
        await bind_tab(svc.repo, "Mine", MINE.team_key)

    asyncio.run(go())
    return svc, sheet


PAGE = "/admin/sheet/tidy"
ORIGIN = {"Origin": "http://testserver"}
HIDDEN = s.IRRow("Note", s.Player("Qqhiddenname", "C", "Qqhiddenteam", 400_000))


def token_in(html: str) -> str:
    return html.split('name="token" value="', 1)[1].split('"', 1)[0]


def consent(svc: Services) -> Any:
    doc = asyncio.run(svc.repo.get(COLLECTION, TAB_BINDINGS)) or {}
    return doc.get(CONSENT)


def confirm(c: Any, html: str, action: str = "tidy") -> Any:
    response = c.post(
        PAGE, data={"token": token_in(html), "action": action}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith(f"{PAGE}?flash=")
    assert SHEET_ID not in response.headers["location"]
    return c.get(response.headers["location"])


def clean(html: str) -> None:
    """Nothing outside the parsed ranges, and never the spreadsheet ID."""
    assert "Qqhidden" not in html
    assert SHEET_ID not in html


# ---------------------------------------------------------------- the preview


def test_the_preview_shows_the_moves_and_cells_of_a_clean_tab() -> None:
    svc, sheet = live(tidy_tab(below=[HIDDEN]))
    html = client(svc).get(PAGE).text
    assert "Tidy my tab: Mine" in html
    assert html.count("<li>Move <strong>") == 2
    assert "<h3>Cells</h3>" in html
    assert 'name="action" value="tidy"' in html
    assert "Tidy and keep in order (" in html
    assert "Keep my tab in order is on." not in html
    assert sheet.writes == 0
    clean(html)


def test_the_preview_shows_the_reasons_for_a_refused_tab() -> None:
    tab = tidy_tab(below=[s.IRRow("Note"), s.IRRow("IR", HIDDEN.player)])
    misspelt = tab.players[0]
    assert isinstance(misspelt, s.Player)
    tab.players = [s.Player(f"Zqx {misspelt.name}", misspelt.pos, misspelt.team), *tab.players[1:]]
    svc, _ = live(tab)
    html = client(svc).get(PAGE).text
    assert "Can't tidy the tab yet" in html
    assert "Row 7 needs a match: confirm it in Admin" in html
    assert "Update your tab first" in html  # the stray IR row: roster sync refuses
    assert 'name="token"' not in html
    assert "<h3>Cells</h3>" not in html
    clean(html)


def test_a_tab_without_a_google_tab_id_is_a_problem_not_a_plan() -> None:
    svc, _ = live(tidy_tab())
    svc.sheet = FakeLeagueSheet(parse_sheet(s.grid(tidy_tab())))  # an .xlsx: no sheet_id
    html = client(svc).get(PAGE).text
    assert "binding or its Google tab ID can&#39;t be confirmed" in html
    assert 'name="token"' not in html


def test_the_preview_dispatches_no_automatic_check() -> None:
    svc, _ = live(tidy_tab())
    asyncio.run(set_enabled(svc.repo, True))  # Auto-update my tab on
    c = browser(svc)  # a client whose pages dispatch the automatic check
    assert trigger(c.get(PAGE).text) is None
    assert trigger(c.get("/players").text) is not None  # its fresh roster is still unchecked


# ---------------------------------------------------------------- the confirm


def test_a_permute_only_confirm_writes_and_turns_consent_on() -> None:
    svc, sheet = live(tidy_tab(below=[HIDDEN]))
    c = client(svc)
    after = confirm(c, c.get(PAGE).text).text
    assert sheet.writes == 1
    assert "The app will keep it in order." in after
    assert "Your tab is in order. Nothing to change." in after
    assert "Keep my tab in order is on." in after
    assert 'value="keep"' not in after  # consent holds: nothing to offer
    assert consent(svc)["tab"] == "Mine"
    clean(after)


def test_a_change_between_preview_and_confirm_is_refused() -> None:
    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text
    other = tidy_tab()  # the owner swapped two more rows meanwhile
    other.players = [*other.players[:1], other.players[2], other.players[1], *other.players[3:]]
    sheet.tabs = list(s.grid(other))
    after = confirm(c, html).text
    assert "Nothing was written: the tab or your roster changed since the preview." in after
    assert sheet.writes == 0
    assert consent(svc) is None


def test_the_confirm_reads_yahoo_fresh_even_with_a_warm_cache() -> None:
    """TO-R4 finding 6: Yahoo fails only after the preview, and no page sees it
    before the POST: the confirm's own forced fetch finds it and writes nothing."""
    from fha.services.refresh import RefreshService

    class Down:
        async def fetch_snapshot(self, *, last_season: bool = True) -> Any:
            raise RuntimeError("Yahoo is down")

    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text  # the preview's forced fetch warms the cache
    svc.refresh = RefreshService(Down(), svc.repo, svc.clock)  # type: ignore[arg-type]
    after = confirm(c, html).text
    assert "Nothing was written: your Yahoo roster couldn&#39;t be checked" in after
    assert sheet.writes == 0
    assert consent(svc) is None


def test_a_refused_confirm_leaves_the_roster_to_the_automatic_check() -> None:
    """The confirm doesn't mark its fresh roster checked: a normal page still
    dispatches the automatic check for the saved generation."""
    from fha.services.refresh import load_cached
    from fha.services.sheet_auto import checked_generation

    svc, sheet = live(tidy_tab())
    asyncio.run(set_enabled(svc.repo, True))  # Auto-update my tab on
    c = browser(svc)
    html = c.get(PAGE).text
    other = tidy_tab()  # the owner swapped two more rows meanwhile
    other.players = [*other.players[:1], other.players[2], other.players[1], *other.players[3:]]
    sheet.tabs = list(s.grid(other))
    after = confirm(c, html).text
    assert "Nothing was written: the tab or your roster changed since the preview." in after
    saved = asyncio.run(load_cached(svc.repo))
    assert saved is not None
    assert asyncio.run(checked_generation(svc.repo)) != saved.fetched_at
    assert trigger(c.get("/players").text) == saved.fetched_at


def test_a_confirm_on_a_tab_since_put_in_order_offers_keep_in_order() -> None:
    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text
    sheet.tabs = list(s.grid(tidy_tab(swapped=False)))
    after = confirm(c, html).text
    assert "Nothing to write: Mine is already in order. " + "Tap Keep in order below" in after
    assert sheet.writes == 0
    assert consent(svc) is None
    assert 'name="action" value="keep"' in after


def test_keep_in_order_saves_consent_with_no_google_write() -> None:
    svc, sheet = live(tidy_tab(swapped=False, below=[HIDDEN]))
    c = client(svc)
    html = c.get(PAGE).text
    assert "Your tab is in order. Nothing to change." in html
    assert "<h3>Cells</h3>" not in html
    after = confirm(c, html, "keep").text
    assert "Mine is in order. The app will keep it in order." in after
    assert sheet.writes == 0
    assert consent(svc)["tab"] == "Mine"
    assert "Keep my tab in order is on." in after
    clean(after)


def test_the_token_signs_the_previews_consent_rev() -> None:
    """TO-R5 finding 1 at the route: a Keep from a preview taken before an "off"
    leaves consent off, even though the confirm's own read comes after it."""
    svc, sheet = live(tidy_tab(swapped=False))
    c = client(svc)
    html = c.get(PAGE).text
    signer = URLSafeTimedSerializer(SETTINGS.session_secret, salt=TIDY_SALT)
    assert signer.loads(token_in(html))["consent_rev"] == 0
    assert "is in order. The app will keep it in order." in confirm(c, html, "keep").text
    assert consent(svc) is not None
    off = c.post(f"{PAGE}/consent", headers=ORIGIN, follow_redirects=True)
    assert "Keep my tab in order is off." in off.text
    again = confirm(c, html, "keep").text
    assert "Nothing was saved: Keep my tab in order was turned off meanwhile" in again
    assert consent(svc) is None
    fresh = c.get(PAGE).text  # a new preview signs the new revision
    assert signer.loads(token_in(fresh))["consent_rev"] == 1
    assert sheet.writes == 0


def test_a_bad_token_or_action_writes_nothing() -> None:
    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text
    forged = c.post(PAGE, data={"token": "forged"}, follow_redirects=True)
    assert "That preview is too old: check it again." in forged.text
    signer = URLSafeTimedSerializer(SETTINGS.session_secret, salt=TIDY_SALT)
    digest = signer.loads(token_in(html))["digest"]
    for payload in (
        7,
        digest,  # the shape before TO-F7: a digest without the preview's revision
        {"digest": digest},
        {"digest": digest, "consent_rev": "0"},
        {"digest": digest, "consent_rev": True},
        {"digest": digest, "consent_rev": 0, "more": 1},
    ):
        for action in ("tidy", "keep"):
            shaped = {"token": signer.dumps(payload), "action": action}
            refused = c.post(PAGE, data=shaped, follow_redirects=True)
            assert "That preview is too old" in refused.text, (payload, action)
    assert consent(svc) is None
    odd = c.post(PAGE, data={"token": token_in(html), "action": "other"})
    assert odd.status_code == 400
    assert sheet.writes == 0


def test_without_writing_or_the_live_sheet_there_is_no_tidy() -> None:
    for missing in ("sheet_writer", "spreadsheet_id", "sheet"):
        svc, _ = live(tidy_tab())
        setattr(svc, missing, None)
        c = client(svc)
        assert "Tidy my tab needs the live sheet with writing on" in c.get(PAGE).text
        assert c.post(PAGE, data={"token": "x"}).status_code == 404


def test_without_yahoo_data_nothing_is_shown_or_written(monkeypatch: Any) -> None:
    from fha.services.refresh import RefreshError
    from fha.web.routes import sheet_tidy as route

    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text
    for error, shown, said in (
        (RefreshError("down"), "No Yahoo data yet (RefreshError).", "no Yahoo data"),
        (SettingsError("bad"), "The stored rating settings are invalid", "settings are invalid"),
    ):

        async def fail(*args: Any, error: Exception = error, **kwargs: Any) -> Any:
            raise error

        monkeypatch.setattr(route, "page_data", fail)
        assert shown in c.get(PAGE).text
        response = c.post(PAGE, data={"token": token_in(html)}, follow_redirects=True)
        assert f"Nothing was written: {said}" in response.text.replace("the stored rating ", "")
    assert sheet.writes == 0


def test_a_yahoo_roster_that_cannot_be_checked_is_neither_planned_nor_written() -> None:
    from fha.services.refresh import RefreshService

    class Down:
        async def fetch_snapshot(self, *, last_season: bool = True) -> Any:
            raise RuntimeError("Yahoo is down")

    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text
    svc.refresh = RefreshService(Down(), svc.repo, svc.clock)  # type: ignore[arg-type]
    page = c.get(PAGE).text
    assert "Your Yahoo roster couldn&#39;t be checked just now" in page
    assert 'name="token"' not in page
    response = c.post(PAGE, data={"token": token_in(html)}, follow_redirects=True)
    assert "Nothing was written: your Yahoo roster couldn&#39;t be checked" in response.text
    assert sheet.writes == 0


def test_a_failed_sheet_read_or_storage_is_said_on_the_preview(monkeypatch: Any) -> None:
    from fha.web.routes import sheet_tidy as route

    svc, _ = live(tidy_tab())
    for error, said in (
        (LeagueSheetError("Sheets API answered HTTP 403"), "couldn&#39;t be read just now"),
        (RepositoryError("down"), "The app&#39;s storage failed. Try again."),
    ):

        async def fail(*args: Any, error: Exception = error) -> Any:
            raise error

        monkeypatch.setattr(route, "preview_tidy", fail)
        assert said in client(svc).get(PAGE).text


R = WriteResult


@pytest.mark.parametrize(
    ("result", "action", "kind", "hint"),
    [
        (R("written", "Written.", attempted=4, applied="yes"), "tidy", "ok", False),
        (R("up_to_date", "Nothing to write."), "tidy", "ok", True),
        (R("up_to_date", "In order."), "keep", "ok", False),
        (
            R("written", "Written, unverified.", "ordering_unverified", applied="yes"),
            "tidy",
            "error",
            False,
        ),
        (
            R("written", "Written, unverified.", "binding_changed", applied="yes"),
            "tidy",
            "error",
            False,
        ),
        (
            R("written", "Written. " + RELEASE_FAILED, applied="yes", release_failed=True),
            "tidy",
            "error",
            False,
        ),
        (R("refused", "Refused.", "ordering_unverified"), "keep", "error", False),
        (R("refused", "Nothing was written: changed.", "tab_changed"), "tidy", "error", False),
        (R("refused", "Off.", "arrange_off"), "tidy", "error", False),
        (R("refused", "No identity.", "problem_identity"), "tidy", "error", False),
        (R("refused", BLOCKED["write_in_progress"], "write_in_progress"), "tidy", "error", False),
        (R("refused", BLOCKED["write_interrupted"], "write_interrupted"), "tidy", "error", False),
        (R("refused", BLOCKED["generation_changed"], "generation_changed"), "tidy", "error", False),
        (R("refused", BLOCKED["earlier_unknown"], "earlier_unknown"), "keep", "error", False),
        (R("unknown", "Lost.", "lost_answer", applied="maybe"), "tidy", "error", False),
        (R("unknown", "Unverified.", "unverified", applied="yes"), "tidy", "error", False),
        (R("rejected", "Rejected."), "tidy", "error", False),
    ],
)
def test_every_result_is_judged_on_its_code_never_on_ok(
    result: WriteResult, action: Any, kind: str, hint: bool
) -> None:
    got, text = outcome(result, action)
    assert got == kind
    assert text.startswith(result.message)
    assert (KEEP_HINT in text) == hint


# ---------------------------------------------------------------- arranging off


def test_with_arranging_off_every_tidy_route_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, sheet = live(tidy_tab())
    c = client(svc)
    html = c.get(PAGE).text
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)
    assert "Ordering isn&#39;t enabled yet." in c.get(PAGE).text
    response = c.post(PAGE, data={"token": token_in(html)}, follow_redirects=True)
    assert "Nothing was written: ordering isn&#39;t enabled yet." in response.text
    keep = c.post(PAGE, data={"token": token_in(html), "action": "keep"}, follow_redirects=True)
    assert "Nothing was written: ordering isn&#39;t enabled yet." in keep.text
    assert sheet.writes == 0
    assert consent(svc) is None
    admin = c.get("/admin").text
    assert "/admin/sheet/tidy" not in admin  # no link, and no switch with no consent stored


# ---------------------------------------------------------------- Admin's switch


def kept() -> tuple[Services, Any]:
    svc, _ = live(tidy_tab(swapped=False, below=[HIDDEN]))
    c = client(svc)
    confirm(c, c.get(PAGE).text, "keep")
    assert consent(svc) is not None
    return svc, c


def test_admin_links_to_tidy_and_says_the_switch_is_off() -> None:
    svc, _ = live(tidy_tab())
    html = client(svc).get("/admin").text
    assert '<a class="btn secondary" href="/admin/sheet/tidy">Tidy my tab →</a>' in html
    assert "Keep my tab in order: off. Tidy my tab turns it on." in html
    assert 'action="/admin/sheet/tidy/consent"' not in html


def test_the_admin_switch_shows_consent_and_withdraws_it() -> None:
    svc, c = kept()
    html = c.get("/admin").text
    assert 'Keep my tab in order: <strong class="good">on</strong>' in html
    assert 'action="/admin/sheet/tidy/consent"' in html
    clean(html)
    response = c.post(f"{PAGE}/consent", headers=ORIGIN, follow_redirects=True)
    assert "Keep my tab in order is off." in response.text
    assert consent(svc) is None
    again = c.post(f"{PAGE}/consent", headers=ORIGIN, follow_redirects=True)
    assert "Keep my tab in order was already off." in again.text


def test_the_admin_switch_cannot_turn_consent_on() -> None:
    svc, _ = live(tidy_tab(swapped=False))
    c = client(svc)
    response = c.post(f"{PAGE}/consent", data={"enabled": "1"}, headers=ORIGIN)
    assert response.status_code == 400
    assert consent(svc) is None
    svc, c = kept()
    assert c.post(f"{PAGE}/consent", data={"enabled": "1"}, headers=ORIGIN).status_code == 400
    assert consent(svc) is not None  # and a stored one is left as it is


def test_the_switch_withdraws_with_arranging_off(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, c = kept()
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)
    html = c.get("/admin").text
    assert 'href="/admin/sheet/tidy"' not in html  # the link is hidden; the switch shows
    assert 'action="/admin/sheet/tidy/consent"' in html
    response = c.post(f"{PAGE}/consent", headers=ORIGIN, follow_redirects=True)
    assert "Keep my tab in order is off." in response.text
    assert consent(svc) is None


def test_admin_derives_the_switch_from_its_own_bindings_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TO-R4 finding 5: the switch comes from the bindings snapshot Admin already
    reads, so a failure in sheet_tidy's own read of that document (the old
    consent-only lookup) can't take Admin down, with arranging off."""
    from fha.services import sheet_tidy

    svc, c = kept()
    monkeypatch.setattr(sheet_arrange, "ARRANGE_ENABLED", False)

    async def down(*args: Any) -> Any:
        raise RepositoryError("down")

    monkeypatch.setattr(sheet_tidy, "_bindings_doc", down)
    response = c.get("/admin")
    assert response.status_code == 200
    assert 'Keep my tab in order: <strong class="good">on</strong>' in response.text
    assert 'action="/admin/sheet/tidy/consent"' in response.text
    svc.spreadsheet_id = "Qqanother-spreadsheet"  # and on hold still shows, from the snapshot
    assert "Keep my tab in order: <strong>on hold</strong>" in c.get("/admin").text


def test_consent_that_no_longer_holds_shows_as_on_hold() -> None:
    svc, c = kept()
    svc.spreadsheet_id = "Qqanother-spreadsheet"  # LEAGUE_SHEET_ID changed
    html = c.get("/admin").text
    assert "Keep my tab in order: <strong>on hold</strong>" in html
    assert "Qqanother" not in html


def test_the_switch_refuses_another_origin_and_says_a_storage_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fha.web.routes import sheet_tidy as route

    svc, c = kept()
    other = c.post(f"{PAGE}/consent", headers={"origin": "https://elsewhere.example"})
    assert other.status_code == 403

    async def down(*args: Any) -> Any:
        raise RepositoryError("down")

    monkeypatch.setattr(route.sheet_tidy, "withdraw_consent", down)
    response = c.post(f"{PAGE}/consent", headers=ORIGIN, follow_redirects=True)
    assert "couldn&#39;t be turned off: the app&#39;s storage failed" in response.text
    assert consent(svc) is not None


# ---------------------------------------------------------------- the Update preview


def test_the_update_preview_disables_its_confirm_while_an_ordering_write_is_unconfirmed() -> None:
    svc, sheet = live(tidy_tab())
    tab = tidy_tab()
    tab.players = list(tab.players[1:])  # my first player is missing: an Update to make
    sheet.tabs = list(s.grid(tab))
    asyncio.run(set_aav_override(svc.repo, first_counted().player_id, 2_000_000))
    now = svc.clock.now()
    attempt = {"at": now, "deadline": now + 600, "source": "manual", "cells": 4}
    asyncio.run(svc.repo.put(WRITE_ATTEMPTS, "a1", {**attempt, "kind": "arrange"}))
    html = client(svc).get("/admin/sheet/update").text
    assert "An ordering write isn&#39;t confirmed yet: check the tab." in html
    assert "An earlier write&#39;s outcome isn&#39;t known yet" not in html
    assert 'name="token"' not in html
    assert '<button type="button" class="btn" disabled>Write these' in html
    asyncio.run(svc.repo.put(WRITE_ATTEMPTS, "a1", {**attempt, "kind": "sync"}))
    synced = client(svc).get("/admin/sheet/update").text  # a sync attempt only warns
    assert "An earlier write&#39;s outcome isn&#39;t known yet" in synced
    assert 'name="token"' in synced


def first_counted() -> Any:
    tab = tidy_tab()
    first = tab.players[0]
    assert isinstance(first, s.Player)
    return next(e.player for e in MINE.roster if row_of(e, 0).name == first.name)


def test_a_buyout_line_is_shown_pinned_and_never_moved() -> None:
    tab = tidy_tab()
    tab.players = [*tab.players[:2], s.Player("", "", "", 450_000), *tab.players[2:]]
    svc, sheet = live(tab)
    c = client(svc)
    html = c.get(PAGE).text
    assert "Pinned, not moved: row 9 ($450,000)." in html
    assert "<td>C9</td>" not in html
    confirm(c, html)
    assert sheet.writes == 1
    assert "Pinned" not in c.get(PAGE).text  # in order now: no changes to list
