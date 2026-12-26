"""A departed player's row on the owner's tab is never matched to another player (plan
docs/plans/stale-row-salary.md §2.1): the story through the app, Admin and the preview."""

import asyncio
import re
from dataclasses import replace
from html import unescape
from typing import Any

from fha.domain.matcher import NO_ALIASES
from fha.domain.sheet_update import sheet_name
from fha.services.free_agents import row_key, set_aav_override
from fha.services.league_sheet import bind_tab, tab_reports
from fha.services.sheet_auto import log_entries
from fha.services.sheet_update import _member
from fha.sources.yahoo.models import RosterEntry
from fha.web.context import Services
from tests.unit.league_sheet import sheets as s
from tests.unit.services.repos import put_rows, stored_rows
from tests.unit.web.helpers import FakeClock, logged_in, make_app
from tests.unit.web.test_admin import flash_of
from tests.unit.web.test_screens import MINE, client
from tests.unit.web.test_sheet_update_page import (
    FIRST,
    LiveSheet,
    mine_tab,
    page,
    seeded,
    token_in,
)

ZED = row_key("Zed Nobody", "C")
KNOWN = 980_000
STALE = "looks like another player's, so matching it would bring the old salary along"
NEW = sheet_name(_member(FIRST, False, {}))  # as the app writes him


def live_tab(tab: s.TeamTab, *, priced: tuple[str, ...] = ()) -> tuple[Services, LiveSheet]:
    svc, sheet = seeded(tab, priced=priced), LiveSheet(tab)
    svc.sheet = svc.sheet_writer = sheet
    return svc, sheet


def row_of(sheet: LiveSheet, name: str) -> Any:
    [tab] = [t for t in asyncio.run(sheet.fetch()).tabs if t.name == "Mine"]
    return next((r for r in tab.rows if r.name == name), None)


def zed_was_here(svc: Services, sheet: LiveSheet) -> None:
    """The app's own match of Zed's row, from when he was on the roster and FIRST wasn't."""
    zed = replace(
        MINE.roster[0],
        player=replace(
            FIRST,
            player_id="departed",
            name="Zed Nobody",
            first_name="Zed",
            last_name="Nobody",
            nhl_team="TB",
            display_position="C",
            eligible_positions=("C",),
        ),
    )
    assert isinstance(zed, RosterEntry)
    then = replace(MINE, roster=(zed, *MINE.roster[1:]))
    asyncio.run(tab_reports(svc.repo, asyncio.run(sheet.fetch()), [then], NO_ALIASES))
    assert asyncio.run(stored_rows(svc.repo))["Mine"][ZED]["player_id"] == "departed"


def check(c: Any, svc: Services) -> None:
    """Open a page past the cache's age (a new Yahoo fetch) and run its automatic check."""
    assert isinstance(svc.clock, FakeClock)
    svc.clock.t += 3600
    html = c.get("/players").text
    found = re.search(r'"fetched_at": *"?([\d.]+)', unescape(html))
    assert found is not None
    c.post(
        "/sheet/auto-update",
        data={"fetched_at": found[1]},
        headers={"Origin": "http://testserver"},
    )


def test_a_dropped_players_row_never_passes_its_salary_to_the_new_player() -> None:
    svc, sheet = live_tab(mine_tab())
    zed_was_here(svc, sheet)
    row = row_of(sheet, "Zed Nobody")
    c = logged_in(make_app(svc, demo=False))

    check(c, svc)  # the new player's cap hit is unknown: skipped
    [skip] = asyncio.run(log_entries(svc.repo))
    assert skip.outcome == "skipped"
    assert f"{FIRST.name}'s cap hit is unknown" in skip.reason

    before = asyncio.run(stored_rows(svc.repo))
    form = {"tab": "Mine", "key": ZED, "player_id": FIRST.player_id}
    flash = flash_of(c.post("/admin/sheet/confirm", data=form, follow_redirects=False))
    assert flash["kind"] == "error"
    assert f"Row {row.row} {STALE}" in flash["text"]
    assert asyncio.run(stored_rows(svc.repo)) == before

    asyncio.run(set_aav_override(svc.repo, FIRST.player_id, KNOWN))
    check(c, svc)
    written = asyncio.run(log_entries(svc.repo))[0]
    assert written.outcome == "written"
    assert written.changes == ("drop Zed Nobody", f"add {NEW}")
    assert row_of(sheet, "Zed Nobody") is None
    new = row_of(sheet, NEW)
    assert (new.row, new.salary) == (row.row, KNOWN)


def test_admin_shows_why_the_owners_left_row_has_no_match_controls() -> None:
    svc, sheet = live_tab(mine_tab())
    zed_was_here(svc, sheet)
    row = row_of(sheet, "Zed Nobody")
    html = unescape(client(svc).get("/admin").text)
    assert (
        f"Row {row.row} {STALE}. Update my tab drops it and adds the new player."
        ' <a href="/admin/sheet/update">Update my tab →</a>'
    ) in html
    assert f'name="key" value="{ZED}"' not in html
    assert f'aria-label="Choose from roster for row {row.row}"' not in html


def test_a_plain_typo_row_on_the_owners_tab_still_confirms() -> None:
    second = MINE.roster[1].player
    svc, sheet = live_tab(mine_tab(misspell=True))
    c = client(svc)
    name = f"Zqx {second.name}"
    key = row_key(name, row_of(sheet, name).position)
    assert f'name="key" value="{key}"' in c.get("/admin").text
    form = {"tab": "Mine", "key": key, "player_id": second.player_id}
    flash = flash_of(c.post("/admin/sheet/confirm", data=form, follow_redirects=False))
    assert flash == {"kind": "ok", "text": "Mine: row matched."}
    assert asyncio.run(stored_rows(svc.repo))["Mine"][key]["player_id"] == second.player_id


def test_a_namesake_with_identical_cells_is_matched_by_unbinding_and_binding() -> None:
    """The tick changes no cell, so there is nothing to confirm: the page says what to do."""
    tab = mine_tab()
    position, team = FIRST.display_position, FIRST.nhl_team
    tab = replace(
        tab,
        players=[
            s.Player(NEW, position, team, KNOWN) if p and p.name == "Zed Nobody" else p
            for p in tab.players
        ],
    )
    svc, sheet = live_tab(tab, priced=(FIRST.player_id,))
    asyncio.run(set_aav_override(svc.repo, FIRST.player_id, KNOWN))
    key = row_key(NEW, position)
    asyncio.run(put_rows(svc.repo, {"Mine": {key: {"player_id": "gone", "how": "written"}}}))
    row = row_of(sheet, NEW).row

    first = unescape(page(svc))
    assert f"row {row} ({NEW}) may be another player's: tick “drop this row”" in first
    ticked = page(svc, f"?tick={row}")
    assert f"Row {row} already holds these values." in ticked
    assert "unbind your tab in Admin and bind it again" in ticked
    assert 'name="token"' not in ticked
    assert "Writing to the sheet is off" not in ticked
    assert "<h3>Cells</h3>" not in ticked

    asyncio.run(bind_tab(svc.repo, "Mine", None))
    asyncio.run(bind_tab(svc.repo, "Mine", MINE.team_key))
    assert "Your tab matches your Yahoo roster. Nothing to change." in page(svc)


def test_the_tick_writes_a_disputed_row_through_the_preview() -> None:
    tab = mine_tab()
    old = s.Player(FIRST.name, FIRST.display_position, FIRST.nhl_team, 5_125_000)
    tab = replace(tab, players=[old if p and p.name == "Zed Nobody" else p for p in tab.players])
    svc, sheet = live_tab(tab, priced=(FIRST.player_id,))
    asyncio.run(set_aav_override(svc.repo, FIRST.player_id, KNOWN))
    key = row_key(FIRST.name, FIRST.display_position)
    asyncio.run(put_rows(svc.repo, {"Mine": {key: {"player_id": "gone", "how": "written"}}}))
    row = row_of(sheet, old.name).row
    c = client(svc)
    html = c.get(f"/admin/sheet/update?tick={row}").text
    data = {"token": token_in(html), "tick": str(row)}
    c.post("/admin/sheet/update", data=data, follow_redirects=False)
    assert sheet.writes == 1
    assert (row_of(sheet, NEW).row, row_of(sheet, NEW).salary) == (row, KNOWN)
    stored = asyncio.run(stored_rows(svc.repo))["Mine"][row_key(NEW, FIRST.display_position)]
    assert stored == {"player_id": FIRST.player_id, "how": "written"}
