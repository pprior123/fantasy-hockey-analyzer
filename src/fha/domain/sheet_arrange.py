"""Arranging the owner's tab: tidy each player's text and order the counted rows
C, LW, RW, D, G, then unknown positions (plan docs/plans/tab-order.md §0.2-§0.4).
Pure; amounts are whole dollars.

Arranging runs only on a tab already in sync with the Yahoo roster: the caller
passes roster sync's plan on the same read, and any change or refusal there
refuses here. It never adds, drops or moves a player to or from IR::

    tidy   = name, position, team rewritten as the app writes them; salary kept
    slots  = the matched counted rows + the range's blank rows
    order  = position rank of the first listed position, salary descending,
             casefolded name, original row
    fill   = players take the slots in row order; leftover slots are cleared
    pinned = nameless salary lines (buyouts): not slots, never written
    IR     = each IR row keeps its player; only its text is tidied

Like the roster sync, edits rewrite only the four cells as values. A row whose
binding key (``row_key``: name + position group) changes gets a rebind. A
refused plan has no edits and no rebinds.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from fha.domain.names import normalize_name, row_key
from fha.domain.sheet_update import (
    CellEdit,
    CellValue,
    Member,
    TabLayout,
    TabRow,
    UpdatePlan,
    in_ir_block,
    row_values,
    sheet_name,
)

_RANK = {"C": 0, "LW": 1, "RW": 2, "D": 3, "G": 4}  # anything else ranks 5, last


@dataclass(frozen=True)
class Binding:
    """A stored row binding: the player a row key reads as, and how it was bound."""

    player_id: str  # "": nobody (a disputed row, which was a departed player's)
    how: str | None


@dataclass(frozen=True)
class Rebind:
    """A player's row key changes: the binding moves from ``old_key`` to ``new_key``.

    ``how`` is the source binding's; None when the old key had none for this player.
    """

    player_id: str
    old_key: str
    new_key: str
    how: str | None


@dataclass(frozen=True)
class ArrangeChange:
    """One player, for the preview: ``tidy`` if his text changes (moved or not),
    else ``move``."""

    action: Literal["move", "tidy"]
    name: str
    from_row: int
    to_row: int


@dataclass(frozen=True)
class ArrangePlan:
    changes: tuple[ArrangeChange, ...]
    edits: tuple[CellEdit, ...]  # empty when refused
    refusals: tuple[str, ...]
    rebinds: tuple[Rebind, ...]  # empty when refused
    kind: Literal["arrange"] = "arrange"

    @property
    def ok(self) -> bool:
        return not self.refusals


def plan_arrange(
    rows: Sequence[TabRow],
    layout: TabLayout,
    roster: Sequence[Member],
    bindings: Mapping[str, Binding],
    *,
    sync: UpdatePlan,
    salary_exact: Mapping[int, float | None],
) -> ArrangePlan:
    """The edits that tidy and order the tab, or the reasons it can't.

    ``bindings``: the tab's stored row bindings by row key. ``sync``: roster sync's
    plan on the same read and roster. ``salary_exact``: each row's salary as read,
    unrounded (the parser's ``salary_exact``), by row number.
    """
    rows = sorted((r for r in rows if r.counted or in_ir_block(r.row, layout)), key=_row_number)
    members = {m.player_id: m for m in roster}
    named = [r for r in rows if r.name]
    owners = Counter(r.player_id for r in named if r.status == "matched")
    refusals = [
        f"Row {r.row} needs a match: confirm it in Admin, or drop it on Update my tab"
        for r in named
        if r.status != "matched" or r.player_id not in members or owners[r.player_id] > 1
    ]
    if sync.changes or sync.refusals:
        refusals.append("Update your tab first")
    cols = (layout.name_column, layout.position_column, layout.team_column, layout.salary_column)
    if len(set(cols) - {None}) != len(cols):
        refusals.append("your tab's position or team column isn't recognised")
    refusals += [f"row {r.row} holds a formula" for r in rows if r.has_formula]
    refusals += [
        f"row {r.row}'s salary isn't a whole-dollar number"
        for r in named
        if r.salary is None or salary_exact.get(r.row) != r.salary
    ]
    placed = [(r, members[r.player_id]) for r in named if r.player_id in members]
    refusals += [
        f"{m.player_id}'s name is missing from Yahoo"
        for _, m in placed
        if not normalize_name(sheet_name(m))
    ]
    if refusals:
        return _refused(refusals)

    key_refusals = _key_refusals(placed, bindings, members)
    if key_refusals:
        return _refused(key_refusals)

    counted = sorted((p for p in placed if p[0].counted), key=_order)
    slots = sorted([r.row for r, _ in counted] + list(layout.blank_rows))
    # Players fill the slots in row order; an IR player keeps his own row.
    targets = {slots[i]: p for i, p in enumerate(counted)}
    targets.update({r.row: (r, m) for r, m in placed if not r.counted})

    olds = {r.row: row_values(r, layout) for r in rows}
    blank: dict[str, CellValue] = dict.fromkeys(layout.columns)
    cells = {n: blank for n in slots}
    changes: list[ArrangeChange] = []
    for dest in sorted(targets):
        r, m = targets[dest]
        new = _tidy(r, m, layout)
        cells[dest] = new
        text = {c: v for c, v in new.items() if c != layout.salary_column}
        if any(olds[r.row][c] != v for c, v in text.items()):
            changes.append(ArrangeChange("tidy", sheet_name(m), r.row, dest))
        elif dest != r.row:
            changes.append(ArrangeChange("move", sheet_name(m), r.row, dest))
    edits = tuple(
        CellEdit(n, c, olds.get(n, blank)[c], v)
        for n, new in sorted(cells.items())
        for c, v in new.items()
        if olds.get(n, blank)[c] != v
    )
    rebinds = tuple(_rebind(r, m, bindings) for r, m in placed if _old_key(r) != _new_key(m))
    return ArrangePlan(tuple(changes), edits, (), rebinds)


# ---------------------------------------------------------------- helpers


def _row_number(r: TabRow) -> int:
    return r.row


def _refused(refusals: list[str]) -> ArrangePlan:
    return ArrangePlan((), (), tuple(dict.fromkeys(refusals)), ())


def _rank(position: str) -> int:
    """C, LW, RW, D, G by the first listed position ("C,LW" is a C); else last."""
    first = re.split(r"[,/]", position)[0].strip().upper()
    return _RANK.get(first, len(_RANK))


def _order(placed: tuple[TabRow, Member]) -> tuple[int, int, str, int]:
    r, m = placed
    return (_rank(m.position), -cast(int, r.salary), sheet_name(m).casefold(), r.row)


def _tidy(r: TabRow, m: Member, layout: TabLayout) -> dict[str, CellValue]:
    """The row's four cells as the app writes them; the salary is the row's own."""
    return {
        layout.name_column: sheet_name(m),
        str(layout.position_column): m.position or None,
        str(layout.team_column): m.team or None,
        layout.salary_column: r.salary,
    }


def _old_key(r: TabRow) -> str:
    return row_key(r.name, r.position)


def _new_key(m: Member) -> str:
    return row_key(sheet_name(m), m.position)


def _key_refusals(
    placed: Sequence[tuple[TabRow, Member]],
    bindings: Mapping[str, Binding],
    members: Mapping[str, Member],
) -> list[str]:
    """Every final key is distinct, and unbound or bound to the same player."""
    refusals: list[str] = []
    seen: dict[str, int] = {}
    for r, m in placed:
        key = _new_key(m)
        if key in seen:
            refusals.append(f"rows {seen[key]} and {r.row} would read as the same player")
        seen.setdefault(key, r.row)
    for r, m in placed:
        stored = bindings.get(_new_key(m))
        if stored is not None and not stored.player_id:
            refusals.append(
                f"row {r.row}'s tidied name was another player's row: unbind your tab in Admin "
                "and bind it again"
            )
        elif stored is not None and stored.player_id != m.player_id:
            other = members.get(stored.player_id)
            who = sheet_name(other) if other is not None else stored.player_id
            refusals.append(f"row {r.row} would read as {who}")
    return refusals


def _rebind(r: TabRow, m: Member, bindings: Mapping[str, Binding]) -> Rebind:
    old = bindings.get(_old_key(r))
    how = old.how if old is not None and old.player_id == m.player_id else None
    return Rebind(m.player_id, _old_key(r), _new_key(m), how)
