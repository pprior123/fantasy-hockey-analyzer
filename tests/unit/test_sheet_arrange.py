"""Arranging the owner's tab (plan docs/plans/tab-order.md §0.2-§0.4): the worked
example, every refusal with its row, the slots, the order, the IR block, the
rebinds, and properties over generated tabs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fha.domain.names import row_key
from fha.domain.sheet_arrange import (
    ArrangeChange,
    ArrangePlan,
    Binding,
    Rebind,
    plan_arrange,
)
from fha.domain.sheet_update import (
    CellEdit,
    CellValue,
    Change,
    Member,
    RowStatus,
    TabLayout,
    TabRow,
    UpdatePlan,
    guard,
    plan_update,
    sheet_name,
)

CLEAN = UpdatePlan(changes=(), edits=(), refusals=(), payroll=0, payroll_after=0, cap=None)

# The plan's worked example: counted rows 6-13 (header 5), IR block 15-16.
LAYOUT = TabLayout(
    name_column="C",
    position_column="D",
    team_column="E",
    salary_column="F",
    first_row=6,
    last_row=13,
    header_row=5,
    blank_rows=(12,),
    empty_ir_rows=(15, 16),
    ir_block=(15, 16),
)


def member(pid: str, first: str, last: str, pos: str, team: str = "TOR") -> Member:
    return Member(pid, first, last, f"{first} {last}", pos, team, False, None)


def tab_row(
    n: int,
    name: str,
    pos: str,
    salary: int | None,
    pid: str | None,
    *,
    team: str = "TOR",
    counted: bool = True,
    status: RowStatus = "matched",
    has_formula: bool = False,
) -> TabRow:
    return TabRow(
        n,
        name,
        pos,
        team,
        salary,
        counted,
        status,
        pid,
        has_formula=has_formula,
    )


SMITH = member("smith", "Bob", "Smith", "LW")
DOE = member("doe", "Jon", "Doe", "D")
ROE = member("roe", "Al", "Roe", "C,LW")
POE = member("poe", "Ed", "Poe", "G")
COE = member("coe", "Cy", "Coe", "C")
LOE = member("loe", "Lu", "Loe", "RW")
ROSTER = (SMITH, DOE, ROE, POE, COE, LOE)

ROWS = (
    tab_row(6, "smith, bob", "_LW", 2_000_000, "smith"),
    tab_row(7, "Doe, Jon", "D", 5_000_000, "doe"),
    tab_row(8, "Roe, Al", "C,LW", 1_000_000, "roe"),
    tab_row(9, "", "", 500_000, None, team="", status="unmatched"),  # a buyout: pinned
    tab_row(10, "Poe, Ed", "G", 3_000_000, "poe"),
    tab_row(11, "Coe, Cy", "C", 4_000_000, "coe"),
    tab_row(13, "Loe, Lu", "RW", 750_000, "loe"),
)


def exact(rows: Sequence[TabRow]) -> dict[int, float | None]:
    return {r.row: None if r.salary is None else float(r.salary) for r in rows}


def bound(rows: Sequence[TabRow], how: str = "auto:exact") -> dict[str, Binding]:
    return {
        row_key(r.name, r.position): Binding(r.player_id, how)
        for r in rows
        if r.name and r.player_id
    }


def arrange(
    rows: Sequence[TabRow] = ROWS,
    roster: Sequence[Member] = ROSTER,
    *,
    layout: TabLayout = LAYOUT,
    bindings: Mapping[str, Binding] | None = None,
    sync: UpdatePlan = CLEAN,
    salary_exact: Mapping[int, float | None] | None = None,
) -> ArrangePlan:
    return plan_arrange(
        rows,
        layout,
        roster,
        bound(rows) if bindings is None else bindings,
        sync=sync,
        salary_exact=exact(rows) if salary_exact is None else salary_exact,
    )


# ---------------------------------------------------------------- applying a plan


Grid = dict[int, dict[str, CellValue]]


def grid(rows: Sequence[TabRow], layout: TabLayout) -> Grid:
    """Every parsed row's four cells; a blank row is all None."""
    cols = layout.columns
    cells: Grid = {n: dict.fromkeys(cols) for n in (*layout.blank_rows, *layout.empty_ir_rows)}
    for r in rows:
        cells[r.row] = {
            layout.name_column: r.name or None,
            layout.position_column or "": r.position or None,
            layout.team_column or "": r.team or None,
            layout.salary_column: r.salary,
        }
    return cells


def applied(rows: Sequence[TabRow], layout: TabLayout, edits: Sequence[CellEdit]) -> Grid:
    cells = grid(rows, layout)
    for e in edits:
        assert cells[e.row][e.column] == e.old, f"stale old value at {e.column}{e.row}"
        cells[e.row][e.column] = e.new
    return cells


def reread(
    rows: Sequence[TabRow], layout: TabLayout, roster: Sequence[Member], plan: ArrangePlan
) -> tuple[tuple[TabRow, ...], TabLayout]:
    """The tab as a fresh read would parse it after the plan's edits."""
    by_name = {sheet_name(m): m.player_id for m in roster}
    counted_rows = {r.row for r in rows if r.counted} | set(layout.blank_rows)
    cells = applied(rows, layout, plan.edits)
    out: list[TabRow] = []
    blank: list[int] = []
    empty_ir: list[int] = []
    for n, c in sorted(cells.items()):
        name = c[layout.name_column]
        if not any(v is not None for v in c.values()):
            (blank if n in counted_rows else empty_ir).append(n)
            continue
        pid = by_name.get(str(name)) if name else None
        out.append(
            TabRow(
                n,
                str(name or ""),
                str(c[layout.position_column or ""] or ""),
                str(c[layout.team_column or ""] or ""),
                c[layout.salary_column],  # type: ignore[arg-type]
                n in counted_rows,
                "matched" if pid else "unmatched",
                pid,
            )
        )
    return tuple(out), replace(layout, blank_rows=tuple(blank), empty_ir_rows=tuple(empty_ir))


def rebound(bindings: Mapping[str, Binding], plan: ArrangePlan) -> dict[str, Binding]:
    out = dict(bindings)
    for rb in plan.rebinds:
        out.pop(rb.old_key, None)
    for rb in plan.rebinds:
        out[rb.new_key] = Binding(rb.player_id, rb.how)
    return out


# ---------------------------------------------------------------- the worked example


def test_the_worked_example() -> None:
    sync = plan_update(
        ROWS,
        LAYOUT,
        ROSTER,
        payroll=16_250_000,
        tab_cap=90_000_000,
        cap=90_000_000,
        active_slots=12,
        ir_slots=2,
    )
    assert sync.up_to_date  # the example tab is in sync

    p = arrange(sync=sync)

    assert p.ok
    assert p.kind == "arrange"
    assert p.refusals == ()
    assert p.changes == (
        ArrangeChange("move", "Coe, Cy", 11, 6),
        ArrangeChange("move", "Roe, Al", 8, 7),
        ArrangeChange("tidy", "Smith, Bob", 6, 8),
        ArrangeChange("move", "Loe, Lu", 13, 10),
        ArrangeChange("move", "Doe, Jon", 7, 11),
        ArrangeChange("move", "Poe, Ed", 10, 12),
    )
    after = applied(ROWS, LAYOUT, p.edits)
    assert [(n, after[n]["C"], after[n]["D"], after[n]["F"]) for n in range(6, 14)] == [
        (6, "Coe, Cy", "C", 4_000_000),
        (7, "Roe, Al", "C,LW", 1_000_000),
        (8, "Smith, Bob", "LW", 2_000_000),
        (9, None, None, 500_000),  # the buyout keeps its place
        (10, "Loe, Lu", "RW", 750_000),
        (11, "Doe, Jon", "D", 5_000_000),
        (12, "Poe, Ed", "G", 3_000_000),
        (13, None, None, None),
    ]
    assert after[13]["E"] is None
    assert 9 not in {e.row for e in p.edits}
    # "smith, bob" / _LW and "Smith, Bob" / LW share a key: nothing to rebind.
    assert p.rebinds == ()

    rows2, layout2 = reread(ROWS, LAYOUT, ROSTER, p)
    again = arrange(rows2, layout=layout2)
    assert (again.changes, again.edits, again.refusals) == ((), (), ())


def test_only_cells_that_change_are_written() -> None:
    p = arrange()
    # Row 7 gets Roe, whose team matches Doe's: the team cell isn't rewritten.
    assert {(e.column, e.new) for e in p.edits if e.row == 7} == {
        ("C", "Roe, Al"),
        ("D", "C,LW"),
        ("F", 1_000_000),
    }
    # Row 13 is left blank: all four cells cleared.
    assert {(e.column, e.old, e.new) for e in p.edits if e.row == 13} == {
        ("C", "Loe, Lu", None),
        ("D", "RW", None),
        ("E", "TOR", None),
        ("F", 750_000, None),
    }


# ---------------------------------------------------------------- refusals


def test_an_unmatched_or_review_row_needs_a_match() -> None:
    rows = (
        *ROWS[:1],
        tab_row(7, "Dooe, Jon", "D", 5_000_000, None, status="unmatched"),
        tab_row(8, "Roe, Al", "C,LW", 1_000_000, None, status="review"),
        *ROWS[3:],
    )
    p = arrange(rows)
    assert p.refusals[:2] == (
        "Row 7 needs a match: confirm it in Admin, or drop it on Update my tab",
        "Row 8 needs a match: confirm it in Admin, or drop it on Update my tab",
    )
    assert (p.edits, p.changes, p.rebinds) == ((), (), ())


def test_two_rows_on_one_player_both_need_a_match() -> None:
    rows = (*ROWS[:2], replace(ROWS[2], player_id="doe"), *ROWS[3:])
    p = arrange(rows)
    assert p.refusals == (
        "Row 7 needs a match: confirm it in Admin, or drop it on Update my tab",
        "Row 8 needs a match: confirm it in Admin, or drop it on Update my tab",
    )


def test_a_row_matched_to_a_player_off_the_roster_needs_a_match() -> None:
    p = arrange(roster=[m for m in ROSTER if m.player_id != "poe"])
    assert p.refusals == ("Row 10 needs a match: confirm it in Admin, or drop it on Update my tab",)


def test_a_named_ir_row_needs_a_match_too() -> None:
    rows = (
        *ROWS,
        tab_row(15, "Ghost, Al", "C", 1_000_000, None, counted=False, status="unmatched"),
    )
    assert arrange(rows).refusals == (
        "Row 15 needs a match: confirm it in Admin, or drop it on Update my tab",
    )


@pytest.mark.parametrize(
    "sync",
    [
        replace(CLEAN, changes=(Change("add", "New, Guy", None, 12),)),
        replace(CLEAN, refusals=("the league cap is unknown",)),
    ],
    ids=["changes", "refusals"],
)
def test_a_tab_out_of_sync_is_updated_first(sync: UpdatePlan) -> None:
    p = arrange(sync=sync)
    assert p.refusals == ("Update your tab first",)
    assert (p.edits, p.changes, p.rebinds) == ((), (), ())


def test_needs_a_match_comes_before_update_first() -> None:
    rows = (*ROWS[:1], replace(ROWS[1], status="unmatched", player_id=None), *ROWS[2:])
    sync = replace(CLEAN, changes=(Change("drop", "Doe, Jon", 7, None),))
    assert arrange(rows, sync=sync).refusals == (
        "Row 7 needs a match: confirm it in Admin, or drop it on Update my tab",
        "Update your tab first",
    )


@pytest.mark.parametrize(
    "layout",
    [
        replace(LAYOUT, position_column=None),
        replace(LAYOUT, team_column=None),
        replace(LAYOUT, team_column="D"),
        replace(LAYOUT, salary_column="C"),
    ],
    ids=["no-position", "no-team", "team-is-position", "salary-is-name"],
)
def test_four_distinct_columns_are_needed(layout: TabLayout) -> None:
    assert arrange(layout=layout).refusals == (
        "your tab's position or team column isn't recognised",
    )


def test_a_formula_anywhere_refuses_with_its_row() -> None:
    rows = (
        replace(ROWS[0], has_formula=True),
        *ROWS[1:3],
        replace(ROWS[3], has_formula=True),  # the pinned buyout too
        *ROWS[4:],
        tab_row(15, "Ike, Al", "C", 1_000_000, "ike", counted=False, has_formula=True),
    )
    roster = (*ROSTER, member("ike", "Al", "Ike", "C"))
    assert arrange(rows, roster).refusals == (
        "row 6 holds a formula",
        "row 9 holds a formula",
        "row 15 holds a formula",
    )


@pytest.mark.parametrize(
    ("salary", "exact_value"),
    [
        (1_000_000, 1_000_000.25),  # fractional
        (None, None),  # ??? or text
        (None, -1_000_000.0),  # negative: SUM adds it, the parser reads None
        (1_000_000, None),  # a stored row: no exact amount
    ],
    ids=["fractional", "text", "negative", "absent"],
)
def test_a_salary_must_be_whole_dollars(salary: int | None, exact_value: float | None) -> None:
    rows = (*ROWS[:2], replace(ROWS[2], salary=salary), *ROWS[3:])
    amounts = {**exact(ROWS), 8: exact_value}
    assert arrange(rows, salary_exact=amounts).refusals == (
        "row 8's salary isn't a whole-dollar number",
    )


def test_a_pinned_line_needs_no_whole_salary() -> None:
    amounts = {**exact(ROWS), 9: 500_000.5}
    assert arrange(salary_exact=amounts).ok


def test_an_ir_row_salary_must_be_whole_dollars_too() -> None:
    rows = (*ROWS, tab_row(15, "Ike, Al", "C", 1_000_000, "ike", counted=False))
    roster = (*ROSTER, member("ike", "Al", "Ike", "C"))
    amounts = {**exact(rows), 15: 999_999.5}
    assert arrange(rows, roster, salary_exact=amounts).refusals == (
        "row 15's salary isn't a whole-dollar number",
    )


@pytest.mark.parametrize(
    ("first", "last", "full"),
    [("", "", ""), (".", "", "")],
    ids=["empty", "punctuation-only"],
)
def test_a_player_with_no_yahoo_name_refuses(first: str, last: str, full: str) -> None:
    roster = (*ROSTER[:4], Member("coe", first, last, full, "C", "TOR", False, None), LOE)
    assert arrange(roster=roster).refusals == ("coe's name is missing from Yahoo",)


def test_two_players_whose_final_keys_collide() -> None:
    # Two forwards both called Bob Smith in Yahoo: their rows couldn't be told apart.
    twin = member("twin", "Bob", "Smith", "C")
    rows = (*ROWS[:3], ROWS[3], ROWS[4], tab_row(11, "Smith, B.", "C", 4_000_000, "twin"), ROWS[6])
    roster = (SMITH, DOE, ROE, POE, twin, LOE)
    p = arrange(rows, roster, bindings={})
    assert p.refusals == ("rows 6 and 11 would read as the same player",)
    assert (p.edits, p.changes, p.rebinds) == ((), (), ())


def test_a_key_stored_for_another_player_refuses() -> None:
    # Coe's tidied key "cy coe|F" is stored for Poe; Loe's for a player off the roster.
    bindings = {
        **bound(ROWS),
        row_key("Coe, Cy", "C"): Binding("poe", "confirmed"),
        row_key("Loe, Lu", "RW"): Binding("gone", "confirmed"),
    }
    p = arrange(bindings=bindings)
    assert p.refusals == ("row 11 would read as Poe, Ed", "row 13 would read as gone")
    assert (p.edits, p.changes, p.rebinds) == ((), (), ())


def test_a_key_that_was_a_departed_players_refuses_without_a_name() -> None:
    # A disputed row's entry names nobody: the refusal says what to do, not "read as ".
    bindings = {**bound(ROWS), row_key("Coe, Cy", "C"): Binding("", "disputed")}
    p = arrange(bindings=bindings)
    assert p.refusals == (
        "row 11's tidied name was another player's row: unbind your tab in Admin and bind it again",
    )
    assert (p.edits, p.changes, p.rebinds) == ((), (), ())


def test_a_key_stored_for_the_same_player_is_fine() -> None:
    bindings = {row_key("Coe, Cy", "C"): Binding("coe", "confirmed")}
    assert arrange(bindings=bindings).ok


def test_every_refusal_is_reported_together() -> None:
    rows = (
        replace(ROWS[0], has_formula=True),
        replace(ROWS[1], status="review", player_id=None),
        *ROWS[2:],
    )
    amounts = {**exact(ROWS), 8: 0.5}
    p = arrange(
        rows,
        layout=replace(LAYOUT, team_column=None),
        sync=replace(CLEAN, refusals=("x",)),
        salary_exact=amounts,
    )
    assert p.refusals == (
        "Row 7 needs a match: confirm it in Admin, or drop it on Update my tab",
        "Update your tab first",
        "your tab's position or team column isn't recognised",
        "row 6 holds a formula",
        "row 8's salary isn't a whole-dollar number",
    )


# ---------------------------------------------------------------- slots and order


def test_a_skipped_row_with_a_position_formula_is_never_written() -> None:
    # Row 12 has no name and a blank salary but a formula in its position cell: the
    # parser skips it, so it's neither a row nor a blank row. Only row 13 is free.
    rows = ROWS[:6]  # rows 6-11; Loe gone, so 13 is blank
    layout = replace(LAYOUT, blank_rows=(13,))
    p = arrange(rows, (SMITH, DOE, ROE, POE, COE), layout=layout)
    assert p.ok
    assert 12 not in {e.row for e in p.edits}
    after = applied(rows, layout, p.edits)
    assert [after[n]["C"] for n in (6, 7, 8, 10, 11, 13)] == [
        "Coe, Cy",
        "Roe, Al",
        "Smith, Bob",
        "Doe, Jon",
        "Poe, Ed",
        None,
    ]


def test_c_lw_sorts_as_c_and_salary_ties_by_name_then_row() -> None:
    a = member("a", "Al", "Bee", "C,LW")
    b = member("b", "Al", "Ace", "C")
    c = member("c", "Bo", "ace", "LW")  # lower case: sorts before "Ace, Zed" casefolded
    d = member("d", "Zed", "Ace", "LW")
    rows = (
        tab_row(6, "Ace, Zed", "LW", 1_000_000, "d"),
        tab_row(7, "ace, Bo", "LW", 1_000_000, "c"),
        tab_row(8, "Bee, Al", "C,LW", 1_000_000, "a"),
        tab_row(10, "Ace, Al", "C", 1_000_000, "b"),
    )
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, (a, b, c, d), layout=layout)
    after = applied(rows, layout, p.edits)
    # C group (C,LW is a C): "ace, al" before "bee, al". LW group: c and d tie on
    # salary, and "ace, bo" < "ace, zed" once casefolded.
    assert [after[n]["C"] for n in (6, 7, 8, 10)] == ["Ace, Al", "Bee, Al", "ace, Bo", "Ace, Zed"]


@pytest.mark.parametrize("order", [("x", "y"), ("y", "x")], ids=["xy", "yx"])
def test_a_full_tie_keeps_the_original_row_order(order: tuple[str, str]) -> None:
    # "F" and "" both rank after G, with the same salary and name, yet their keys
    # differ (group F and "?"): only the original row tells them apart.
    players = {"x": member("x", "Al", "Ace", "F"), "y": member("y", "Al", "Ace", "")}
    rows = tuple(
        tab_row(n, "Ace, Al", players[pid].position, 1_000_000, pid)
        for n, pid in zip((6, 7), order, strict=True)
    )
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, tuple(players.values()), layout=layout)
    assert p.ok
    assert p.edits == ()


def test_an_unknown_position_goes_last_and_salary_descends() -> None:
    odd = member("odd", "Oz", "Odd", "Util")
    blank = member("nil", "Ni", "Nil", "")
    goalie = member("g", "Gus", "Goal", "G")
    cheap = member("cheap", "Cal", "Cheap", "C")
    rich = member("rich", "Ric", "Rich", "C")
    rows = (
        tab_row(6, "Odd, Oz", "Util", 9_000_000, "odd"),
        tab_row(7, "Nil, Ni", "", 8_000_000, "nil"),
        tab_row(8, "Goal, Gus", "G", 1_000_000, "g"),
        tab_row(10, "Cheap, Cal", "C", 1_000_000, "cheap"),
        tab_row(11, "Rich, Ric", "C", 5_000_000, "rich"),
    )
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, (odd, blank, goalie, cheap, rich), layout=layout)
    after = applied(rows, layout, p.edits)
    assert [after[n]["C"] for n in (6, 7, 8, 10, 11)] == [
        "Rich, Ric",
        "Cheap, Cal",
        "Goal, Gus",
        "Odd, Oz",
        "Nil, Ni",
    ]
    assert after[11]["D"] is None  # Yahoo gave no position: the cell is cleared


def test_tidy_writes_yahoo_name_position_and_team() -> None:
    rows = (tab_row(6, "COE CY", "c", 4_000_000, "coe", team="tor"),)
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, (replace(COE, team="TB"),), layout=layout)
    assert p.changes == (ArrangeChange("tidy", "Coe, Cy", 6, 6),)
    assert {(e.column, e.new) for e in p.edits} == {("C", "Coe, Cy"), ("D", "C"), ("E", "TB")}


def test_blank_rows_end_up_after_the_players() -> None:
    rows = (tab_row(13, "Coe, Cy", "C", 4_000_000, "coe"),)
    layout = replace(LAYOUT, blank_rows=(6, 7, 8))
    p = arrange(rows, (COE,), layout=layout)
    assert p.changes == (ArrangeChange("move", "Coe, Cy", 13, 6),)
    after = applied(rows, layout, p.edits)
    assert after[6]["C"] == "Coe, Cy"
    assert all(v is None for v in after[13].values())


# ---------------------------------------------------------------- the IR block


def test_ir_players_keep_their_rows_and_no_counted_player_lands_in_ir() -> None:
    ike = member("ike", "Al", "Ike", "C")
    ula = member("ula", "Ula", "Una", "D")
    rows = (
        *ROWS,
        tab_row(15, "ike, al", "_C", 6_000_000, "ike", counted=False),
        tab_row(17, "Una, Ula", "D", 7_000_000, "ula", counted=False),
    )
    # IR block 15-17 with row 16 an empty IR row, between the two IR players.
    layout = replace(LAYOUT, ir_block=(15, 17), empty_ir_rows=(16,))
    p = arrange(rows, (*ROSTER, ike, ula), layout=layout)
    assert p.ok
    assert ArrangeChange("tidy", "Ike, Al", 15, 15) in p.changes
    assert {e.row for e in p.edits} & {16, 17} == set()
    after = applied(rows, layout, p.edits)
    assert (after[15]["C"], after[15]["D"], after[15]["F"]) == ("Ike, Al", "C", 6_000_000)
    assert all(v is None for v in after[16].values())
    assert after[17]["C"] == "Una, Ula"
    counted_names = {after[n]["C"] for n in range(6, 14)}
    assert {"Ike, Al", "Una, Ula"} & counted_names == set()


def test_a_named_ir_row_outside_the_block_is_left_alone() -> None:
    # Sync refuses it ("labelled IR outside the IR rows"); arranging never writes it.
    rows = (*ROWS, tab_row(20, "Contact, Al", "", 0, None, counted=False, status="unmatched"))
    p = arrange(rows, sync=replace(CLEAN, refusals=("row 20 is labelled IR",)))
    assert p.refusals == ("Update your tab first",)


# ---------------------------------------------------------------- rebinds


def test_a_row_whose_key_changes_is_rebound_with_its_how() -> None:
    # Position blank on the tab ("?" group) becomes Yahoo's C ("F" group).
    rows = (
        tab_row(6, "Coe, Cy", "", 4_000_000, "coe"),
        tab_row(7, "Doe, Jon", "Defense", 1, "doe"),
    )
    layout = replace(LAYOUT, blank_rows=())
    bindings = {"cy coe|?": Binding("coe", "confirmed"), "jon doe|D": Binding("doe", "auto:x")}
    p = arrange(rows, (COE, DOE), layout=layout, bindings=bindings)
    assert p.rebinds == (Rebind("coe", "cy coe|?", "cy coe|F", "confirmed"),)


def test_a_rebind_with_no_stored_binding_carries_no_how() -> None:
    rows = (tab_row(6, "Coe, Cy", "", 4_000_000, "coe"),)
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, (COE,), layout=layout, bindings={})
    assert p.rebinds == (Rebind("coe", "cy coe|?", "cy coe|F", None),)


def test_a_source_key_bound_to_another_player_lends_no_how() -> None:
    rows = (tab_row(6, "Coe, Cy", "", 4_000_000, "coe"),)
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, (COE,), layout=layout, bindings={"cy coe|?": Binding("doe", "confirmed")})
    assert p.rebinds == (Rebind("coe", "cy coe|?", "cy coe|F", None),)


def test_rebinds_are_in_row_order_and_cover_ir_rows() -> None:
    ike = member("ike", "Al", "Ike", "C")
    rows = (
        tab_row(6, "Doe, Jon", "", 1_000_000, "doe"),
        tab_row(7, "Coe, Cy", "", 4_000_000, "coe"),
        tab_row(15, "Ike, Al", "", 2_000_000, "ike", counted=False),
    )
    layout = replace(LAYOUT, blank_rows=())
    p = arrange(rows, (COE, DOE, ike), layout=layout, bindings={})
    assert [rb.player_id for rb in p.rebinds] == ["doe", "coe", "ike"]
    assert p.rebinds[0] == Rebind("doe", "jon doe|?", "jon doe|D", None)


# ---------------------------------------------------------------- properties

POSITIONS = ("C", "LW", "RW", "D", "G", "C,LW", "LW,RW", "", "Util")


def _messy(draw: st.DrawFn, m: Member) -> tuple[str, str, str]:
    """The tab's text for ``m``: as the app writes it, or an old hand-typed form."""
    style = draw(st.sampled_from(("tidy", "lower", "first-last", "underscore")))
    name = sheet_name(m)
    if style == "lower":
        name = name.lower()
    elif style == "first-last":
        name = f"{m.first_name} {m.last_name}"
    pos = f"_{m.position}" if style == "underscore" and m.position else m.position
    team = m.team.lower() if style == "lower" else m.team
    return name, pos, team


@st.composite
def tabs(
    draw: st.DrawFn,
) -> tuple[tuple[TabRow, ...], TabLayout, tuple[Member, ...], dict[str, Binding]]:
    header = draw(st.integers(2, 6))
    kinds = draw(
        st.lists(st.sampled_from(("player", "blank", "pinned", "skipped")), min_size=1, max_size=9)
    )
    ir_kinds = draw(st.lists(st.sampled_from(("player", "empty")), max_size=3))
    first = header + 1
    last = first + len(kinds) - 1
    rows: list[TabRow] = []
    roster: list[Member] = []
    blank: list[int] = []
    empty_ir: list[int] = []

    def player(n: int, counted: bool) -> None:
        i = len(roster)
        m = Member(
            f"p{i}",
            draw(st.sampled_from(("Al", "Bo", "Cy"))),
            f"Last{i}",
            "",
            draw(st.sampled_from(POSITIONS)),
            draw(st.sampled_from(("TOR", "BOS", ""))),
            not counted,
            None,
        )
        roster.append(m)
        name, pos, team = _messy(draw, m)
        salary = draw(st.sampled_from((500_000, 1_000_000, 2_500_000, 7_000_000)))
        rows.append(TabRow(n, name, pos, team, salary, counted, "matched", m.player_id))

    for n, kind in enumerate(kinds, start=first):
        if kind == "player":
            player(n, True)
        elif kind == "blank":
            blank.append(n)
        elif kind == "pinned":
            rows.append(TabRow(n, "", "", "", 250_000, True, "unmatched", None))
    for n, kind in enumerate(ir_kinds, start=last + 1):
        if kind == "player":
            player(n, False)
        else:
            empty_ir.append(n)
    layout = TabLayout(
        name_column="C",
        position_column="D",
        team_column="E",
        salary_column="F",
        first_row=first,
        last_row=last,
        header_row=header,
        blank_rows=tuple(blank),
        empty_ir_rows=tuple(empty_ir),
        ir_block=(last + 1, last + len(ir_kinds)) if ir_kinds else None,
    )
    keep = draw(st.lists(st.booleans(), min_size=len(rows), max_size=len(rows)))
    bindings = {
        row_key(r.name, r.position): Binding(str(r.player_id), "confirmed")
        for r, k in zip(rows, keep, strict=True)
        if r.player_id and k
    }
    return tuple(rows), layout, tuple(roster), bindings


def _payroll(cells: Grid, layout: TabLayout) -> int:
    return sum(
        v
        for n, c in cells.items()
        if layout.first_row <= n <= layout.last_row
        and isinstance(v := c[layout.salary_column], int)
    )


@settings(max_examples=60, deadline=None)
@given(tabs())
def test_arranging_properties(
    tab: tuple[tuple[TabRow, ...], TabLayout, tuple[Member, ...], dict[str, Binding]],
) -> None:
    rows, layout, roster, bindings = tab
    p = arrange(rows, roster, layout=layout, bindings=bindings)
    assert p.ok, p.refusals
    guard(p.edits, rows, layout)

    before, after = grid(rows, layout), applied(rows, layout, p.edits)
    slots = {r.row for r in rows if r.counted and r.name} | set(layout.blank_rows)
    ir_players = {r.row: r for r in rows if not r.counted}
    # Pinned lines, skipped rows and empty IR rows are never edited.
    assert {e.row for e in p.edits} <= slots | set(ir_players)
    # Each player's four cells end up in exactly one row: the salary goes with the
    # name, position and team are that player's Yahoo values, and an IR player keeps
    # his row.
    by_name = {sheet_name(m): m.player_id for m in roster}
    members = {m.player_id: m for m in roster}
    seen = [by_name[str(c["C"])] for c in after.values() if c["C"]]
    assert sorted(seen) == sorted(m.player_id for m in roster)
    salary = {r.player_id: r.salary for r in rows if r.player_id}
    for n, c in after.items():
        if c["C"]:
            pid = by_name[str(c["C"])]
            assert c["F"] == salary[pid]
            assert (c["D"], c["E"]) == (members[pid].position or None, members[pid].team or None)
            assert (n in ir_players) == (n > layout.last_row)
    for n, r in ir_players.items():
        assert by_name[str(after[n]["C"])] == r.player_id
    assert _payroll(after, layout) == _payroll(before, layout)

    # Arranging twice gives nothing to do.
    rows2, layout2 = reread(rows, layout, roster, p)
    again = arrange(rows2, roster, layout=layout2, bindings=rebound(bindings, p))
    assert (again.changes, again.edits, again.refusals, again.rebinds) == ((), (), (), ())
