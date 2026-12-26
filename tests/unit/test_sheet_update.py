"""The owner's-tab update plan (SPEC §4a "Writing"): every edit, every refusal,
and a property that no edit ever leaves the allowed cells."""

from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fha.domain.sheet_update import (
    CellEdit,
    Change,
    GuardError,
    Member,
    SalaryGap,
    TabLayout,
    TabRow,
    allowed_rows,
    guard,
    plan_update,
    salary_gaps,
    sheet_name,
)

CAP = 10_000_000
# Header on row 6, the PAYROLL range F7:F12, IR rows 14-16 below it.
LAYOUT = TabLayout(
    name_column="C",
    position_column="D",
    team_column="E",
    salary_column="F",
    first_row=7,
    last_row=12,
    header_row=6,
    blank_rows=(11, 12),
    empty_ir_rows=(15, 16),
    ir_block=(13, 16),
)


def row(n: int, name: str, salary: int | None = 1_000_000, **kw: object) -> TabRow:
    counted = n <= LAYOUT.last_row
    pid = kw.pop("player_id", name.lower())
    status = kw.pop("status", "matched")
    return TabRow(n, name, "C", "TOR", salary, counted, status, pid, **kw)  # type: ignore[arg-type]


def member(pid: str, *, in_ir: bool = False, aav: int | None = 2_000_000, **kw: str) -> Member:
    first, last = kw.get("first", pid.title()), kw.get("last", "Last")
    return Member(
        pid,
        first,
        last,
        kw.get("full", f"{first} {last}"),
        kw.get("pos", "LW"),
        kw.get("team", "TB"),
        in_ir,
        aav,
    )


# Rows 7-10 counted (4 x $1M), row 14 an IR row.
ROWS = (
    row(7, "Ann"),
    row(8, "Bo"),
    row(9, "Cy"),
    row(10, "Di"),
    row(14, "Ike", salary=3_000_000),
)
ROSTER = (*(member(p) for p in ("ann", "bo", "cy", "di")), member("ike", in_ir=True))


def plan(
    rows: tuple[TabRow, ...] = ROWS,
    roster: tuple[Member, ...] = ROSTER,
    *,
    payroll: int | None = None,
    cap: int | None = CAP,
    tab_cap: int | None = CAP,
    layout: TabLayout = LAYOUT,
    ticked: tuple[int, ...] = (),
    priced: tuple[str, ...] = (),
    active: int = 25,
    ir: int = 3,
):  # type: ignore[no-untyped-def]
    if payroll is None:
        payroll = sum(r.salary or 0 for r in rows if r.counted)
    return plan_update(
        rows,
        layout,
        roster,
        payroll=payroll,
        tab_cap=tab_cap,
        cap=cap,
        active_slots=active,
        ir_slots=ir,
        ticked=ticked,
        priced=priced,
    )


def cells(edits: tuple[CellEdit, ...]) -> dict[str, object]:
    return {f"{e.column}{e.row}": e.new for e in edits}


# ---------------------------------------------------------------- nothing to do


def test_a_tab_that_matches_the_roster_is_up_to_date() -> None:
    p = plan()
    assert p.up_to_date
    assert (p.edits, p.changes, p.refusals) == ((), (), ())
    assert p.payroll_after == p.payroll == 4_000_000
    assert p.room_after == CAP - 4_000_000


# ---------------------------------------------------------------- the four edits


def test_a_drop_clears_the_row_and_an_add_reuses_it() -> None:
    rows = (*ROWS[:1], replace(ROWS[1], status="unmatched", player_id=None), *ROWS[2:])
    roster = (
        ROSTER[0],
        *ROSTER[2:],
        member("ed", aav=1_500_000, first="Ed", last="Eagle", pos="C,LW"),
    )
    p = plan(rows, roster)
    assert p.ok
    assert p.changes == (Change("drop", "Bo", 8, None), Change("add", "Eagle, Ed", None, 8))
    assert cells(p.edits) == {"C8": "Eagle, Ed", "D8": "C,LW", "E8": "TB", "F8": 1_500_000}
    assert [(e.old, e.new) for e in p.edits if e.column == "C"] == [("Bo", "Eagle, Ed")]
    assert p.added == ((8, "ed"),)
    assert p.payroll_after == 4_000_000 - 1_000_000 + 1_500_000


def test_an_add_without_a_drop_takes_the_first_blank_row() -> None:
    p = plan(ROWS, (*ROSTER, member("ed")))
    assert p.changes == (Change("add", "Last, Ed", None, 11),)
    assert {e.row for e in p.edits} == {11}
    assert all(e.old is None for e in p.edits)


def test_a_plain_drop_clears_all_four_cells() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="unmatched", player_id=None), ROWS[4])
    p = plan(rows, ROSTER[:3] + ROSTER[4:])
    assert cells(p.edits) == dict.fromkeys(("C10", "D10", "E10", "F10"))
    assert p.payroll_after == 3_000_000


def test_a_move_to_ir_copies_the_row_verbatim_and_frees_its_cap_hit() -> None:
    roster = (member("ann", in_ir=True), *ROSTER[1:])
    p = plan(ROWS, roster)
    assert p.changes == (Change("to_ir", "Ann", 7, 15),)
    assert cells(p.edits) == {
        "C7": None,
        "D7": None,
        "E7": None,
        "F7": None,
        "C15": "Ann",
        "D15": "C",
        "E15": "TOR",  # verbatim: the sheet's own team text, not Yahoo's code
        "F15": 1_000_000,
    }
    assert p.payroll_after == 3_000_000


def test_back_from_ir_takes_a_freed_counted_row_first() -> None:
    rows = (*ROWS[:1], replace(ROWS[1], status="unmatched", player_id=None), *ROWS[2:])
    roster = (ROSTER[0], *ROSTER[2:4], member("ike"))  # Ike leaves IR, Bo dropped
    p = plan(rows, roster)
    assert Change("back", "Ike", 14, 8) in p.changes
    assert cells(p.edits)["C8"] == "Ike"
    assert cells(p.edits)["F8"] == 3_000_000
    assert cells(p.edits)["C14"] is None
    assert p.payroll_after == 4_000_000 - 1_000_000 + 3_000_000


def test_a_swap_with_every_ir_row_full_reuses_the_row_it_frees() -> None:
    layout = replace(LAYOUT, empty_ir_rows=())
    roster = (member("ann", in_ir=True), *ROSTER[1:4], member("ike"))  # Ann in, Ike out
    p = plan(ROWS, roster, layout=layout)
    assert p.ok
    assert set(p.changes) == {Change("to_ir", "Ann", 7, 14), Change("back", "Ike", 14, 7)}
    assert cells(p.edits) == {"C7": "Ike", "F7": 3_000_000, "C14": "Ann", "F14": 1_000_000}


def test_an_add_into_an_ir_slot_goes_to_an_empty_ir_row() -> None:
    p = plan(ROWS, (*ROSTER, member("ed", in_ir=True, aav=4_000_000)))
    assert p.changes == (Change("add", "Last, Ed", None, 15),)
    assert p.payroll_after == p.payroll  # IR rows aren't counted


def test_a_ticked_review_row_is_dropped() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="review", player_id=None), ROWS[4])
    roster = ROSTER[:3] + ROSTER[4:]
    assert not plan(rows, roster).ok
    p = plan(rows, roster, ticked=(10,))
    assert p.ok
    assert p.changes == (Change("drop", "Di", 10, None),)


def test_a_cell_cleared_and_refilled_with_its_own_value_is_no_edit() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="unmatched", player_id=None), ROWS[4])
    roster = (*ROSTER[:3], ROSTER[4], member("di2", first="Di", last="", full="Di", pos="C"))
    p = plan(rows, roster)
    # Same name and position as the dropped row: only the team and salary change.
    assert cells(p.edits) == {"E10": "TB", "F10": 2_000_000}


# ---------------------------------------------------------------- the name


@pytest.mark.parametrize(
    ("first", "last", "full", "expected"),
    [
        ("Ann", "Able", "Ann Able", "Able, Ann"),
        ("James", "van Riemsdyk", "James van Riemsdyk", "van Riemsdyk, James"),
        ("", "", "James van Riemsdyk", "van Riemsdyk, James"),
        ("", "", "Madonna", "Madonna"),
        ("Cher", "", "", "Cher"),
    ],
)
def test_sheet_name_is_last_comma_first(first: str, last: str, full: str, expected: str) -> None:
    assert sheet_name(Member("1", first, last, full, "C", "TB", False, 1)) == expected


# ---------------------------------------------------------------- refusals


def refused(p) -> str:  # type: ignore[no-untyped-def]
    assert not p.ok
    assert p.edits == ()
    return " | ".join(p.refusals)


def test_over_the_cap_is_refused_with_the_amount() -> None:
    p = plan(ROWS, (*ROSTER, member("ed", aav=7_000_000)))
    assert "over the cap by $1,000,000" in refused(p)
    assert p.added == ()
    assert p.room_after == -1_000_000


def test_exactly_at_the_cap_is_allowed() -> None:
    assert plan(ROWS, (*ROSTER, member("ed", aav=6_000_000))).ok


def test_an_unknown_cap_hit_for_an_incoming_player_is_refused() -> None:
    p = plan(ROWS, (*ROSTER, member("ed", aav=None)))
    assert "Ed Last's cap hit is unknown" in refused(p)


def test_an_unknown_cap_hit_makes_the_payroll_after_unknown() -> None:
    p = plan(ROWS, (*ROSTER, member("ed", aav=None)))
    assert (p.payroll_after, p.room_after) == (None, None)
    # His full cap hit must fit when he's acquired, even into an IR slot (cap.py).
    p = plan(ROWS, (*ROSTER, member("ed", in_ir=True, aav=None)))
    assert p.payroll_after is None
    assert "Ed Last's cap hit is unknown" in refused(p)


def test_no_room_after_without_a_cap() -> None:
    assert plan(cap=None).room_after is None


def test_a_tab_without_position_and_team_columns_moves_names_and_salaries_only() -> None:
    layout = replace(LAYOUT, position_column=None, team_column=None)
    roster = (member("ann", in_ir=True), *ROSTER[1:])
    p = plan(ROWS, roster, layout=layout)
    assert cells(p.edits) == {"C7": None, "F7": None, "C15": "Ann", "F15": 1_000_000}
    p = plan(ROWS, (*ROSTER, member("ed")), layout=layout)
    assert "no position or NHL team column" in refused(p)


def test_an_unsettled_review_row_is_refused() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="review", player_id=None), ROWS[4])
    assert "row 10 (Di) awaits match review" in refused(plan(rows, ROSTER[:3] + ROSTER[4:]))


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"payroll": 4_000_003}, "PAYROLL isn't the sum of its own counted rows"),
        ({"tab_cap": CAP + 1}, "CAP differs from the league cap"),
        ({"tab_cap": None}, "CAP differs from the league cap"),
        ({"cap": None}, "the league cap is unknown"),
    ],
)
def test_a_tab_that_disagrees_with_itself_is_refused(kwargs: dict[str, int], reason: str) -> None:
    assert reason in refused(plan(**kwargs))


def test_rounding_within_half_a_dollar_a_row_is_not_a_disagreement() -> None:
    # Four summed rows: up to (4 + 1) / 2 = $2.50 apart is rounding.
    assert plan(payroll=4_000_002).ok
    assert plan(payroll=3_999_998).ok
    assert not plan(payroll=4_000_003).ok


def test_a_negative_salary_anywhere_on_the_tab_is_refused() -> None:
    rows = (*ROWS[:4], replace(ROWS[4], salary=None, negative_salary=True))
    assert "row 14 (Ike) has a negative salary" in refused(plan(rows))


def test_formulas_block_a_drop_and_a_move() -> None:
    rows = (
        *ROWS[:3],
        replace(ROWS[3], status="unmatched", player_id=None, has_formula=True),
        ROWS[4],
    )
    assert "row 10 (Di) holds a formula" in refused(plan(rows, ROSTER[:3] + ROSTER[4:]))
    rows = (replace(ROWS[0], has_formula=True), *ROWS[1:])
    roster = (member("ann", in_ir=True), *ROSTER[1:])
    assert "row 7 (Ann) holds a formula: move it by hand" in refused(plan(rows, roster))


def test_a_move_needs_a_salary_number() -> None:
    rows = (*ROWS[:4], replace(ROWS[4], salary=None))
    roster = (*ROSTER[:4], member("ike"))
    assert "row 14 (Ike) has no salary number" in refused(plan(rows, roster))


def test_no_free_row_is_refused() -> None:
    layout = replace(LAYOUT, blank_rows=(), empty_ir_rows=())
    p = plan(ROWS, (*ROSTER, member("ed"), member("fay", in_ir=True)), layout=layout)
    reasons = refused(p)
    assert "no free blank row inside the PAYROLL range for Ed Last" in reasons
    assert "no free IR row below the PAYROLL range for Fay Last" in reasons


def test_a_tab_without_position_or_team_columns_cannot_take_a_new_row() -> None:
    layout = replace(LAYOUT, team_column=None)
    assert "no position or NHL team column" in refused(
        plan(ROWS, (*ROSTER, member("ed")), layout=layout)
    )
    # ...but drops and moves still work.
    roster = (member("ann", in_ir=True), *ROSTER[1:])
    assert plan(ROWS, roster, layout=layout).ok


def test_column_a_as_a_player_column_is_refused() -> None:
    assert "column A" in refused(plan(layout=replace(LAYOUT, name_column="A")))


@pytest.mark.parametrize(("active", "ir"), [(3, 3), (25, 0)])
def test_slot_counts_are_checked_as_invariants(active: int, ir: int) -> None:
    assert "more than the league's" in refused(plan(active=active, ir=ir))


def test_every_reason_is_listed_once() -> None:
    p = plan(ROWS, (*ROSTER, member("ed", aav=None), member("fay", aav=None)), cap=None)
    assert len(p.refusals) == len(set(p.refusals)) >= 3


# ---------------------------------------------------------------- the guard


def test_allowed_rows_are_the_range_and_the_ir_rows_never_the_header() -> None:
    assert allowed_rows(ROWS, LAYOUT) == frozenset({7, 8, 9, 10, 11, 12, 14, 15, 16})
    layout = replace(LAYOUT, first_row=6)  # a header inside the range
    assert 6 not in allowed_rows(ROWS, layout)


@pytest.mark.parametrize(
    "edit",
    [
        CellEdit(13, "C", None, "x"),  # between the range and the IR rows
        CellEdit(6, "C", "NAME", "x"),  # the header row
        CellEdit(20, "C", None, "x"),  # below everything: contact details
        CellEdit(7, "A", None, "IR"),  # column A
        CellEdit(7, "G", None, 1),  # another column
        CellEdit(7, "C", None, 1.5),  # type: ignore[arg-type]
    ],
)
def test_the_guard_rejects_edits_outside_the_allowed_cells(edit: CellEdit) -> None:
    with pytest.raises(GuardError):
        guard([edit], ROWS, LAYOUT)


def test_the_guard_accepts_every_planned_edit() -> None:
    p = plan(ROWS, (member("ann", in_ir=True), *ROSTER[1:], member("ed")))
    guard(p.edits, ROWS, LAYOUT)  # no error


# ---------------------------------------------------------------- the property


@st.composite
def scenarios(
    draw: st.DrawFn,
) -> tuple[tuple[TabRow, ...], TabLayout, tuple[Member, ...], tuple[int, ...], tuple[str, ...]]:
    first = draw(st.integers(2, 8))
    size = draw(st.integers(1, 10))
    last = first + size - 1
    n_ir = draw(st.integers(0, 4))
    ir_rows = list(range(last + 2, last + 2 + n_ir))
    rows: list[TabRow] = []
    blank: list[int] = []
    roster: list[Member] = []
    ticked: list[int] = []
    for r in [*range(first, last + 1), *ir_rows]:
        kind = draw(st.sampled_from(["blank", "matched", "unmatched", "review"]))
        if kind == "blank":
            blank.append(r)
            continue
        pid = f"p{r}"
        status = "matched" if kind == "matched" else kind
        rows.append(
            TabRow(
                r,
                f"N{r}",
                "C",
                "T",
                draw(st.sampled_from([0, 1_000_000, 2_000_000, 3_000_000, None])),
                r <= last,
                status,
                pid if kind == "matched" else None,
            )  # type: ignore[arg-type]
        )
        if kind == "matched":
            aav = draw(st.sampled_from([None, 1, 1_000_000, 2_500_000]))
            roster.append(Member(pid, "F", f"L{r}", f"F L{r}", "C", "T", draw(st.booleans()), aav))
        if kind == "review" and draw(st.booleans()):
            ticked.append(r)
    for i in range(draw(st.integers(0, 4))):
        roster.append(
            Member(f"new{i}", "F", f"New{i}", f"F New{i}", "C", "T", draw(st.booleans()), 1_000_000)
        )
    empty_ir = [r for r in ir_rows if r in blank]
    layout = TabLayout(
        "C",
        "D",
        "E",
        "F",
        first,
        last,
        first - 1,
        tuple(r for r in blank if r <= last),
        tuple(empty_ir),
        (ir_rows[0], ir_rows[-1]) if ir_rows else None,
    )
    ids = [*(m.player_id for m in roster), "nobody"]
    priced = tuple(draw(st.lists(st.sampled_from(ids), unique=True)))
    return tuple(rows), layout, tuple(roster), tuple(ticked), priced


@settings(max_examples=300)
@given(scenarios())
def test_no_planned_edit_ever_leaves_the_allowed_cells(scenario) -> None:  # type: ignore[no-untyped-def]
    rows, layout, roster, ticked, priced = scenario
    payroll = sum(r.salary or 0 for r in rows if r.counted)
    p = plan_update(
        rows,
        layout,
        roster,
        payroll=payroll,
        tab_cap=10**12,
        cap=10**12,
        active_slots=99,
        ir_slots=99,
        ticked=ticked,
        priced=priced,
    )
    guard(p.edits, rows, layout)
    allowed = allowed_rows(rows, layout)
    for e in p.edits:
        assert e.row in allowed
        assert e.column in {"C", "D", "E", "F"}
        assert e.row != layout.header_row
    if p.ok:
        # Every roster player ends up named on the tab, in the right part.
        names = {r.row: r.name for r in rows}
        names.update({e.row: e.new for e in p.edits if e.column == "C"})  # type: ignore[misc]
        assert sum(1 for n in names.values() if n) == len(roster)
        # A priced gap ends at the known cap hit wherever the row went; no other salary moves.
        salaries = {r.row: r.salary for r in rows}
        salaries.update({e.row: e.new for e in p.edits if e.column == "F"})  # type: ignore[misc]
        at = {r.player_id: r.row for r in rows}
        at |= {r.player_id: c.to_row for r in rows for c in p.changes if c.from_row == r.row}
        known = {m.player_id: m.aav for m in roster}
        gaps = {g.player_id for g in salary_gaps(rows, layout, roster)}
        for r in rows:
            if r.status == "matched":
                fixed = r.player_id in gaps and r.player_id in priced
                assert salaries[at[r.player_id]] == (known[r.player_id] if fixed else r.salary)
        counted = sum(v or 0 for n, v in salaries.items() if n <= layout.last_row)
        assert p.payroll_after == counted


# ---------------------------------------------------------------- exact messages and boundaries


def test_an_unticked_review_row_is_neither_dropped_nor_written() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="review", player_id=None), ROWS[4])
    p = plan(rows, ROSTER[:3] + ROSTER[4:])
    assert p.changes == ()
    assert p.refusals == (
        "row 10 (Di) awaits match review: tick “drop this row”, or confirm it in Admin",
    )


def test_a_left_rows_refusal_asks_for_the_tick_only() -> None:
    di = replace(ROWS[3], status="review", player_id=None, left=True)
    rows = (*ROWS[:3], di, ROWS[4])
    p = plan(rows, ROSTER[:3] + ROSTER[4:])
    assert (p.changes, p.edits) == ((), ())
    assert p.refusals == (
        "row 10 (Di) may be another player's: tick “drop this row” to add the new player at "
        "the known cap hit",
    )
    assert [c.action for c in plan(rows, ROSTER[:3] + ROSTER[4:], ticked={10}).changes] == ["drop"]


def test_a_stale_player_id_on_an_unmatched_row_is_not_a_match() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="unmatched"), ROWS[4])  # still says "di"
    p = plan(rows, ROSTER)
    assert p.changes == (Change("drop", "Di", 10, None), Change("add", "Last, Di", None, 10))


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"cap": None}, "the league cap is unknown (the summary tab's cap cell)"),
        ({"tab_cap": 1}, "the tab's CAP differs from the league cap: fix the tab by hand first"),
        (
            {"payroll": 1},
            "the tab's PAYROLL isn't the sum of its own counted rows: fix the tab by hand first",
        ),
        (
            {"layout": replace(LAYOUT, name_column="A")},
            "the tab's player columns include column A, which holds the IR labels",
        ),
    ],
)
def test_refusal_messages(kwargs: dict[str, object], reason: str) -> None:
    assert plan(**kwargs).refusals == (reason,)  # type: ignore[arg-type]


def test_the_over_cap_and_no_column_messages() -> None:
    p = plan(ROWS, (*ROSTER, member("ed", aav=7_000_000)))
    assert p.refusals == (
        "over the cap by $1,000,000 after these changes: fix the Yahoo roster first",
    )
    p = plan(ROWS, (*ROSTER, member("ed")), layout=replace(LAYOUT, position_column=None))
    assert p.refusals == (
        "the tab has no position or NHL team column, so a new row can't be written",
    )


def test_a_move_to_ir_with_no_free_ir_row_says_ir() -> None:
    layout = replace(LAYOUT, empty_ir_rows=())
    p = plan(ROWS, (member("ann", in_ir=True), *ROSTER[1:]), layout=layout)
    assert p.refusals == (
        "no free IR row below the PAYROLL range for Ann Last: add one to the tab by hand",
    )


def test_payroll_tolerance_with_an_odd_number_of_rows() -> None:
    rows = (*ROWS[:3], ROWS[4])  # three counted rows: (3 + 1) / 2 = $2 is rounding
    roster = (*ROSTER[:3], ROSTER[4])
    assert plan(rows, roster, payroll=3_000_002).ok
    assert not plan(rows, roster, payroll=3_000_003).ok


def test_slot_counts_exactly_at_the_limits_are_fine() -> None:
    full = (*ROWS[:4], row(11, "Eve"), row(12, "Fay"), ROWS[4], row(15, "Gus"))
    roster = (*ROSTER, member("eve"), member("fay"), member("gus", in_ir=True))
    layout = replace(LAYOUT, blank_rows=(), empty_ir_rows=(16,))
    assert plan(full, roster, layout=layout, active=6, ir=2).ok
    assert not plan(full, roster, layout=layout, active=5, ir=2).ok
    assert not plan(full, roster, layout=layout, active=6, ir=1).ok


def test_adds_and_drops_count_toward_the_slot_limits() -> None:
    assert not plan(ROWS, (*ROSTER, member("ed")), active=4).ok  # 5 after the add
    rows = (*ROWS[:3], replace(ROWS[3], status="unmatched", player_id=None), ROWS[4])
    assert plan(rows, (*ROSTER[:3], ROSTER[4], member("ed")), active=4).ok  # 4 after


def test_an_ir_row_right_below_the_range_is_not_counted() -> None:
    layout = replace(LAYOUT, empty_ir_rows=(13,))
    p = plan(ROWS, (*ROSTER, member("ed", in_ir=True, aav=5_000_000)), layout=layout)
    assert p.changes == (Change("add", "Last, Ed", None, 13),)
    assert p.payroll_after == p.payroll


def test_an_add_in_the_last_row_of_the_range_is_counted() -> None:
    layout = replace(LAYOUT, blank_rows=(12,))
    p = plan(ROWS, (*ROSTER, member("ed", aav=5_000_000)), layout=layout)
    assert p.payroll_after == p.payroll + 5_000_000


def test_the_guard_refuses_column_a_even_when_it_is_a_player_column() -> None:
    layout = replace(LAYOUT, name_column="A")
    with pytest.raises(GuardError, match="edit outside the allowed cells: A7"):
        guard([CellEdit(7, "A", None, "x")], ROWS, layout)


def test_the_guard_names_the_cell_and_the_problem() -> None:
    with pytest.raises(GuardError, match="edit outside the allowed cells: C13"):
        guard([CellEdit(13, "C", None, "x")], ROWS, LAYOUT)
    with pytest.raises(GuardError, match="edit with an unwritable value at C7"):
        guard([CellEdit(7, "C", None, 1.5)], ROWS, LAYOUT)  # type: ignore[arg-type]


# ---------------------------------------------------------------- round 1 (PR #22)


def test_slot_messages_for_the_tab_as_read_and_after_the_edits() -> None:
    assert plan(active=3).refusals == (
        "the tab would list 4 players outside IR, more than the league's 3: check the Yahoo roster",
    )
    assert plan(ir=0).refusals == (
        "the tab would list 1 IR players, more than the league's 0: check the Yahoo roster",
    )
    # Fine as read, too many after: only the second message.
    assert plan(ROWS, (*ROSTER, member("ed")), active=4).refusals == (
        "the tab would list 5 players outside IR, more than the league's 4: check the Yahoo roster",
    )


def test_a_payroll_range_far_longer_than_a_roster_is_refused() -> None:
    long = replace(LAYOUT, last_row=7 + 2 * 25)  # 51 rows: twice 25, plus one
    assert plan(layout=long).refusals == (
        "the PAYROLL range covers 51 rows, more than twice the league's 25 roster spots: "
        "check that it covers only your player rows",
    )
    assert plan(layout=replace(LAYOUT, last_row=6 + 2 * 25)).ok  # exactly twice


def test_a_row_with_no_name_is_never_dropped() -> None:
    salary_line = row(11, "", salary=500_000, status="unmatched", player_id=None)
    rows = (*ROWS[:4], salary_line, ROWS[4])
    layout = replace(LAYOUT, blank_rows=(12,))
    p = plan(rows, ROSTER, layout=layout)
    assert p.up_to_date
    p = plan(rows, (*ROSTER, member("ed")), layout=layout)
    assert p.changes == (Change("add", "Last, Ed", None, 12),)  # not row 11


def test_free_rows_go_out_in_player_id_order_whatever_yahoo_lists_first() -> None:
    a, b = member("ed"), member("fay")
    assert plan(ROWS, (*ROSTER, a, b)).edits == plan(ROWS, (b, *ROSTER, a)).edits


# ---------------------------------------------------------------- round 2 (PR #22)


def test_a_named_ir_row_outside_the_ir_block_is_refused_and_never_written() -> None:
    stray = row(20, "Gm Contact", status="unmatched", player_id=None)
    p = plan((*ROWS, stray))
    assert p.refusals == (
        "row 20 is labelled IR outside the IR rows right below the PAYROLL range: "
        "fix the tab by hand first",
    )
    assert 20 not in allowed_rows((*ROWS, stray), LAYOUT)
    with pytest.raises(GuardError):
        guard([CellEdit(20, "C", "Gm Contact", None)], (*ROWS, stray), LAYOUT)


def test_a_stale_tab_may_list_a_few_rows_too_many() -> None:
    rows = (*ROWS[:3], replace(ROWS[3], status="unmatched", player_id=None), ROWS[4])
    p = plan(rows, (*ROSTER[:3], ROSTER[4]), active=3)  # 4 listed, 3 slots: Di goes
    assert p.ok, p.refusals
    # Five IR rows against one IR slot is past the slack of 3: the shape is doubted.
    irs = tuple(row(r, f"I{r}") for r in range(13, 18))
    layout = replace(LAYOUT, empty_ir_rows=(), ir_block=(13, 17))
    roster = (*ROSTER[:4], *(member(f"i{r}", in_ir=True) for r in range(13, 18)))
    assert plan((*ROWS[:4], *irs), roster, layout=layout, ir=1).refusals[0] == (
        "the tab lists 4 players and 5 IR players, far more than the league's 25 and 1: "
        "check what the PAYROLL range and the IR rows cover"
    )
    assert plan((*ROWS[:4], *irs), roster, layout=layout, ir=2).ok is False  # after-check only


def test_exactly_the_slack_over_the_slot_counts_is_not_doubted() -> None:
    def doubted(p) -> bool:  # type: ignore[no-untyped-def]
        return any("far more than the league's" in r for r in p.refusals)

    assert not doubted(plan(active=1))  # 4 listed = 1 slot + SLACK
    assert doubted(plan(active=0))
    irs = tuple(row(r, f"I{r}") for r in range(13, 17))
    layout = replace(LAYOUT, empty_ir_rows=())
    roster = (*ROSTER[:4], *(member(f"i{r}", in_ir=True) for r in range(13, 17)))
    assert not doubted(plan((*ROWS[:4], *irs), roster, layout=layout, ir=1))  # 4 = 1 + SLACK
    assert doubted(plan((*ROWS[:4], *irs), roster, layout=layout, ir=0))


# ---------------------------------------------------------------- Codex review (PR #22 + #23)


def test_a_dropped_row_with_no_salary_number_still_clears_its_salary_cell() -> None:
    # The cell may hold text ("???"): the parsed None says nothing about blankness, so
    # the clear is always sent, or the text would outlive the drop and the row would
    # never be free again.
    for n in (10, 14):  # a counted row and an IR row
        dropped = replace(next(r for r in ROWS if r.row == n), salary=None, status="unmatched")
        rows = tuple(dropped if r.row == n else r for r in ROWS)
        p = plan(rows, tuple(m for m in ROSTER if m.player_id != dropped.player_id))
        assert p.ok, p.refusals
        assert cells(p.edits) == dict.fromkeys((f"C{n}", f"D{n}", f"E{n}", f"F{n}"))
        assert CellEdit(n, "F", None, None) in p.edits


def test_a_freed_row_with_no_salary_number_refilled_by_an_add_writes_the_cap_hit() -> None:
    dropped = replace(ROWS[3], salary=None, status="unmatched", player_id=None)
    p = plan((*ROWS[:3], dropped, ROWS[4]), (*ROSTER[:3], ROSTER[4], member("ed")))
    assert cells(p.edits)["F10"] == 2_000_000
    assert [e for e in p.edits if (e.row, e.column) == (10, "F")] == [
        CellEdit(10, "F", None, 2_000_000)
    ]


@pytest.mark.parametrize(
    "stray",
    [
        row(20, "gm@example.com", status="unmatched", player_id=None),
        row(20, "gm@example.com", status="review", player_id=None),
        row(20, "gm@example.com", status="matched", player_id="ike"),  # same as a player's
        row(20, "gm@example.com", status="unmatched", player_id=None, has_formula=True),
        row(20, "gm@example.com", status="unmatched", player_id=None, negative_salary=True),
    ],
)
def test_a_named_ir_row_outside_the_ir_block_is_never_named(stray: TabRow) -> None:
    # It may be a contact line: refused by row number, in no change and no message.
    p = plan((*ROWS, stray), ticked=(20,))
    assert not p.ok
    shown = repr((p.changes, p.refusals))
    assert "gm@example.com" not in shown
    assert "row 20 is labelled IR outside the IR rows" in shown


# ---------------------------------------------------------------- salary gaps and priced rows


# The plain roster at the salaries the sheet holds: no gaps.
KNOWN = (
    *(member(p, aav=1_000_000) for p in ("ann", "bo", "cy", "di")),
    member("ike", in_ir=True, aav=3_000_000),
)


def known(pid: str, aav: int | None, *, in_ir: bool = False) -> tuple[Member, ...]:
    """``KNOWN`` with one player's cap hit (and slot) changed."""
    return tuple(member(pid, aav=aav, in_ir=in_ir) if m.player_id == pid else m for m in KNOWN)


def with_row(n: int, **kw: object) -> tuple[TabRow, ...]:
    return tuple(replace(r, **kw) if r.row == n else r for r in ROWS)  # type: ignore[arg-type]


def test_a_salary_that_differs_from_the_known_cap_hit_is_a_gap() -> None:
    assert salary_gaps(ROWS, LAYOUT, KNOWN) == ()
    assert salary_gaps(ROWS, LAYOUT, known("bo", 980_000)) == (
        SalaryGap(8, "bo", "Bo", 1_000_000, 980_000),
    )
    # The IR block's rows too.
    assert salary_gaps(ROWS, LAYOUT, known("ike", 1, in_ir=True)) == (
        SalaryGap(14, "ike", "Ike", 3_000_000, 1),
    )


@pytest.mark.parametrize(
    ("aav", "gap"),
    [(999_998, True), (999_999, False), (1_000_001, False), (1_000_002, True), (0, True)],
)
def test_a_dollar_apart_is_rounding_not_a_gap(aav: int, gap: bool) -> None:
    assert bool(salary_gaps(ROWS, LAYOUT, known("bo", aav))) is gap


def test_a_missing_salary_is_a_gap_when_the_cap_hit_is_known() -> None:
    rows = with_row(8, salary=None)
    assert salary_gaps(rows, LAYOUT, KNOWN) == (SalaryGap(8, "bo", "Bo", None, 1_000_000),)
    assert salary_gaps(rows, LAYOUT, known("bo", None)) == ()


def test_only_matched_rows_of_the_players_part_have_gaps() -> None:
    far = known("bo", 5)
    for status in ("unmatched", "review"):  # a stale player ID on the row counts for nothing
        assert salary_gaps(with_row(8, status=status), LAYOUT, far) == ()
    assert salary_gaps(ROWS, LAYOUT, tuple(m for m in far if m.player_id != "bo")) == ()
    # A row outside the IR block may be a contact line: never named.
    stray = row(20, "gm@example.com", player_id="ike", salary=1)
    assert salary_gaps((*ROWS, stray), LAYOUT, KNOWN) == ()


def test_gaps_come_in_the_order_of_the_rows() -> None:
    roster = tuple(replace(m, aav=5) for m in reversed(KNOWN))
    assert [g.row for g in salary_gaps(ROWS, LAYOUT, roster)] == [7, 8, 9, 10, 14]


def test_a_priced_row_gets_the_known_cap_hit_and_nothing_else_changes() -> None:
    p = plan(ROWS, known("bo", 980_000), priced=("bo",))
    assert p.ok
    assert p.changes == (Change("salary", "Bo", 8, 8),)
    assert p.edits == (CellEdit(8, "F", 1_000_000, 980_000),)
    assert p.payroll_after == 3_980_000
    assert not p.up_to_date
    assert p.added == ()


def test_a_second_gap_is_left_alone() -> None:
    roster = tuple(replace(m, aav=5) for m in KNOWN)
    p = plan(ROWS, roster, priced=("cy",))
    assert p.edits == (CellEdit(9, "F", 1_000_000, 5),)
    assert p.changes == (Change("salary", "Cy", 9, 9),)
    assert plan(ROWS, roster).up_to_date  # not asked for: nothing changes


def test_a_priced_blank_or_text_salary_is_filled() -> None:
    p = plan(with_row(8, salary=None), KNOWN, priced=("bo",))
    assert p.edits == (CellEdit(8, "F", None, 1_000_000),)
    assert (p.payroll, p.payroll_after) == (3_000_000, 4_000_000)


def test_a_priced_ir_row_is_not_in_the_payroll() -> None:
    p = plan(ROWS, known("ike", 9_000_000, in_ir=True), priced=("ike",))
    assert p.edits == (CellEdit(14, "F", 3_000_000, 9_000_000),)
    assert p.payroll_after == p.payroll == 4_000_000


def test_a_priced_move_to_ir_writes_the_known_cap_hit_in_the_ir_row() -> None:
    roster = known("ann", 980_000, in_ir=True)
    p = plan(ROWS, roster, priced=("ann",))
    assert p.ok
    assert p.changes == (Change("to_ir", "Ann", 7, 15), Change("salary", "Ann", 7, 15))
    after = cells(p.edits)
    assert (after["C15"], after["E15"], after["F15"], after["F7"]) == ("Ann", "TOR", 980_000, None)
    assert p.payroll_after == 3_000_000  # the old amount leaves; the new one isn't counted
    # Unpriced, the move copies the sheet's salary.
    p = plan(ROWS, roster)
    assert p.changes == (Change("to_ir", "Ann", 7, 15),)
    assert cells(p.edits)["F15"] == 1_000_000


def test_a_priced_move_back_from_ir_counts_the_known_cap_hit() -> None:
    roster = known("ike", 980_000)
    p = plan(ROWS, roster, priced=("ike",))
    assert p.changes == (Change("back", "Ike", 14, 11), Change("salary", "Ike", 14, 11))
    assert cells(p.edits)["F11"] == 980_000
    assert cells(p.edits)["F14"] is None
    assert p.payroll_after == 4_980_000
    p = plan(ROWS, roster)
    assert p.changes == (Change("back", "Ike", 14, 11),)
    assert p.payroll_after == 7_000_000


@pytest.mark.parametrize(("n", "pid", "in_ir"), [(7, "ann", True), (14, "ike", False)])
def test_a_row_with_no_salary_number_moves_only_when_priced(n: int, pid: str, in_ir: bool) -> None:
    rows = with_row(n, salary=None)
    name = pid.title()
    unmovable = f"row {n} ({name}) has no salary number: fix it by hand first"
    p = plan(rows, known(pid, 980_000, in_ir=in_ir), priced=(pid,))
    target = 15 if in_ir else 11
    assert p.ok, p.refusals
    assert cells(p.edits)[f"F{target}"] == 980_000
    assert CellEdit(n, "F", None, None) in p.edits  # the old cell may hold text
    assert plan(rows, known(pid, 980_000, in_ir=in_ir)).refusals == (unmovable,)
    # No known cap hit, so no gap: the tick is ignored.
    assert plan(rows, known(pid, None, in_ir=in_ir), priced=(pid,)).refusals == (unmovable,)


def test_a_priced_swap_with_every_ir_row_full() -> None:
    roster = (*known("ann", 980_000, in_ir=True)[:4], member("ike", aav=2_500_000))
    p = plan(ROWS, roster, layout=replace(LAYOUT, empty_ir_rows=()), priced=("ike", "ann"))
    assert p.changes == (
        Change("to_ir", "Ann", 7, 14),
        Change("salary", "Ann", 7, 14),
        Change("back", "Ike", 14, 7),
        Change("salary", "Ike", 14, 7),
    )
    assert cells(p.edits) == {"C7": "Ike", "F7": 2_500_000, "C14": "Ann", "F14": 980_000}
    assert p.payroll_after == 3_000_000 + 2_500_000


def test_a_salary_change_with_no_move_comes_after_the_moves_and_before_the_adds() -> None:
    rows = with_row(10, status="unmatched", player_id=None)
    roster = (
        member("ann", in_ir=True, aav=1_000_000),
        member("bo", aav=5),
        *KNOWN[2:3],
        KNOWN[4],
        member("ed"),
    )
    p = plan(rows, roster, priced=("bo",))
    assert p.changes == (
        Change("drop", "Di", 10, None),
        Change("to_ir", "Ann", 7, 15),
        Change("salary", "Bo", 8, 8),
        Change("add", "Last, Ed", None, 7),
    )


def test_a_priced_move_with_no_free_row_is_refused() -> None:
    layout = replace(LAYOUT, empty_ir_rows=())
    p = plan(ROWS, known("ann", 5, in_ir=True), layout=layout, priced=("ann",))
    assert p.changes == (Change("to_ir", "Ann", 7, None), Change("salary", "Ann", 7, None))
    assert p.refusals == (
        "no free IR row below the PAYROLL range for Ann Last: add one to the tab by hand",
    )


def test_a_formula_refuses_a_priced_row() -> None:
    rows = with_row(8, has_formula=True)
    p = plan(rows, known("bo", 5), priced=("bo",))
    assert p.refusals == ("row 8 (Bo) holds a formula: change it by hand",)
    assert p.edits == ()
    assert plan(rows, known("bo", 5)).up_to_date  # not asked for: as before
    # A move refuses a formula, priced or not, with or without a number.
    for salary in (1_000_000, None):
        rows = with_row(7, has_formula=True, salary=salary)
        for priced in ((), ("ann",)):
            p = plan(rows, known("ann", 5, in_ir=True), priced=priced)
            assert p.refusals == ("row 7 (Ann) holds a formula: move it by hand",)


def test_a_priced_row_must_fit_the_cap() -> None:
    assert plan(ROWS, known("bo", 7_000_000), priced=("bo",)).ok  # exactly at the cap
    p = plan(ROWS, known("bo", 7_000_002), priced=("bo",))
    assert p.refusals == ("over the cap by $2 after these changes: fix the Yahoo roster first",)
    assert p.edits == ()


@pytest.mark.parametrize("pid", ["bo", "nobody", "ed", "di"])
def test_a_priced_player_with_no_gap_is_ignored(pid: str) -> None:
    # Bo's salary is right, "nobody" is unknown, Ed has no row, Di's row isn't his.
    rows = with_row(10, status="unmatched")
    roster = (*KNOWN[:3], KNOWN[4], member("di", aav=5), member("ed"))
    assert plan(rows, roster, priced=(pid,)) == plan(rows, roster)


def test_the_guard_accepts_priced_edits() -> None:
    p = plan(ROWS, known("ann", 5, in_ir=True), priced=("ann",))
    assert p.edits
    guard(p.edits, ROWS, LAYOUT)  # no error


def test_a_skipped_row_does_not_hide_the_gaps_below_it() -> None:
    roster = known("cy", 5)
    gap = SalaryGap(9, "cy", "Cy", 1_000_000, 5)
    rows = with_row(8, status="unmatched", player_id=None)
    assert salary_gaps(rows, LAYOUT, roster) == (gap,)
    stray = row(20, "gm@example.com", player_id="ike", salary=1)
    assert salary_gaps((stray, *ROWS), LAYOUT, roster) == (gap,)


def test_a_row_priced_at_zero_still_counts_as_a_player() -> None:
    p = plan(ROWS, known("bo", 0), priced=("bo",), active=3)
    assert p.refusals == (
        "the tab would list 4 players outside IR, more than the league's 3: check the Yahoo roster",
    )
