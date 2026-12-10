# Plan: keep my tab ordered C, LW, RW, D, G, and tidy its old rows

Status: **draft**, 2026-12-10, waiting for quality-mgr's plan review (TO-P1). The owner needs no review of plans.

## The request

The owner (2026-12-10, relayed by the operator, `fha-team/docs/relay-2026-12-10-tab-order.md`): "can we make it so my
spreadsheet being used is always ordered by forwards then defenders then goalies? And order forwards by C, LW, then
RW. further can you do a one-time fix to my spreadsheet to fix ordering and formatting to be cleaner yourself before
updating the app"

On formatting: "the way the app currently fills it in is correct, except it doesn't re-order rows to fit the
positions ordering. but there are old rows from before the app that are bad formatting (not capitalized names, _LW,
etc.) I previously used underscore so I could just order the rows alphabetically by position in google sheets,
that's not needed anymore".

## What the code does now (verified 2026-12-10)

- The writer plans **value-only edits to four cells** of a row (name, position, team, salary;
  `domain/sheet_update.py`). A move to or from IR copies those four cells. Rows are never inserted or deleted.
  Column A, the header and every other cell are never written (SPEC §4a "Writing"; `guard`).
- **Row bindings** are keyed by `row_key(name, position)`, i.e. normalized name + position group (F/D/G/?)
  (`services/free_agents.py:42-45`, `services/league_sheet.py:33, 419-420`). They don't use the row number or the
  name's format. "smith, bob", "Smith, Bob" and "Bob Smith" all normalize to `bob smith`, and `_LW`, `LW` and
  `C,LW` are all group F (`domain/names.py:87-95, 245-255`). A reorder leaves every binding intact. A tidy keeps the
  key unless the position group or the normalized name changes (a blank or mixed position becoming Yahoo's, or a
  misspelling corrected).
- **Every gate counts `changes`, not `edits`:**
  - `UpdatePlan.up_to_date` is `ok and not changes` (`domain/sheet_update.py:124-126`);
  - the manual confirm returns "Nothing to write" on `up_to_date` (`services/sheet_update.py:328`);
  - the automatic pre-check returns on `not plan.changes` (`services/sheet_auto.py:324, 336`);
  - the read-back's "nothing left to change" checks `after.plan.changes` (`services/sheet_update.py:652-653`);
  - the preview page shows "Nothing to change" (`templates/sheet_update.html:21-22`).

  So reorder and tidy edits need `Change`s of their own, or they are never written and never shown.
- `plan.added` holds each added player's row **after** the write, and `bind_written_rows` binds those rows' keys
  (`services/sheet_update.py:531, 558-572`).

## 0. Decisions

1. **Mechanism: rewrite the four cells as values; never move whole rows.**
   - Ordering permutes the four-cell values over the counted range, through the same `CellEdit`s, `guard` and atomic
     `batchUpdate`. SPEC §4a's contract holds unchanged: no row is inserted or deleted, column A and every other cell
     are never written, and no cell outside the parsed ones is read.
   - **Assumption:** the owner's player rows hold nothing else that belongs to the player, in any other column
     (contract years, notes). His answer supports it: the rows the app writes fill only those four cells, and he
     calls them correct. If he says otherwise, this decision is revisited (QUESTION FOR PAUL sent with the plan;
     §3).
   - Cell formatting (bold, colours) stays with the row position, as for today's moves.
2. **The order**, over the counted range (the PAYROLL range):
   - **group:** C, LW, RW, D, G, then rows with no recognisable position. The group is the **first** position in the
     row's position cell, as written after the tidy. Yahoo writes `C,LW` for a C/LW player, so he sorts as a C.
   - **within a group:** salary descending, then the name (casefolded), then the original row.
   - The key uses only values on the tab after the write, never TTLTST (it changes daily and isn't on the tab).
     So an ordered tab plans zero edits, and the stored-sheet pre-check, the read-back and the preview digest all
     see the same order.
   - Free (blank) rows go after the last player.
   - **The IR block is not reordered.** Its rows keep their places and their `IR`/`IR+` labels (column A).
3. **Pinned rows stay where they are.** The order fills the counted range's other rows around them:
   - a row with **no name** (a salary line, a buyout);
   - a row with a **formula** in any of its four cells (rewriting it would destroy the formula);
   - a named row whose salary cell holds **no number** (`???`). Rewriting it would lose the text, and the read-back
     can't verify it.

   Pinned rows never refuse the plan; the preview lists them ("row 14 stays: it holds a formula"). Without this, one
   such row would stop every automatic update.
4. **Tidy** (the one-time fix, then kept). For each **matched** row, counted or IR, the name, position and team
   cells are rewritten the way the app writes an added player: `sheet_name(member)` ("Last, First" from Yahoo, never
   by title-casing the cell), `member.position` (Yahoo's `display_position`, so `_LW` becomes `LW`), and
   `member.team`. The **salary is never changed** by the tidy; a moved row's salary is copied as parsed (whole
   dollars), as today's moves do.
   - **Unmatched rows follow the existing rules, unchanged.** On the owner's own tab, a named row matched to no
     roster player is a drop (cleared), and the roster player it should have been, if any, is an add written in
     the app's format. The net effect is the tidy the owner asked for. A row awaiting review refuses until it is
     confirmed or ticked in Admin, as now. The relay's "leave an unmatched row as is" isn't needed on this tab: the
     update already handles it, and the preview lists it as a drop.
5. **When it runs.**
   - **The manual "Update my tab"** always tidies and orders. It is also the one-time fix: Admin shows a **"Tidy my
     tab"** line while the tab isn't tidy and in order, linking to the Update page. That page's preview lists every
     move and tidy, and the owner confirms with the signed digest, as today. There is no second write path.
   - **The automatic update never makes the first rewrite.** It tidies and orders only when the tab as read is
     already tidy and in order (`arranged(rows, layout, roster)`, pure). It then keeps it so: an add or drop shifts
     the rows it must.
     - Otherwise it plans as today (roster edits only) and adds a note to its banner and log entry: "your tab isn't
       in order: Admin → Tidy my tab previews the fix".
     - If there is nothing else to write, it logs one skip with code `tab_untidy`; an identical skip isn't stored
       twice, so this is one log entry.
     - Existing automatic updates keep working until the owner confirms the tidy once.
6. **Changes.** `Action` gains two kinds:
   - `"move"`: a player whose four cells change row (`from_row` → `to_row`);
   - `"tidy"`: a row whose text the tidy rewrites (`from_row` = `to_row` unless it also moves).

   A player who is tidied and moved gets one `"tidy"` change with both rows. Every gate keyed on `changes` then
   sees the work. The read-back's "nothing left to change" also catches a non-idempotent order. A drop, add or IR
   move that also lands somewhere else by the order keeps its own kind, with `to_row` set to the final row.
7. **Bindings.**
   - `plan.added` holds each added player's **final** row after the order.
   - For each tidied row whose `row_key` changes, the write binds the new key to the same player and carries the old
     entry's `how`, so `confirmed` stays confirmed. The old key is left, as keys are never pruned today.
   - This goes through `bind_written_rows`, extended to take `(key, player_id, how)` entries. Otherwise a corrected
     key could come out AMBIGUOUS on the next read (two roster players with one name and group) and refuse every
     plan.
8. **Unchanged:** every refusal and check in SPEC §4a (shape, cap, formulas in cells to change, review rows, slot
   counts, protections, the digest, the 35-second budget, the fresh roster read on the automatic path).

### Worked example

Counted rows 6–13, IR block 15–16. Tab as read:

| Row | Name | Pos | Team | Salary | Note |
|---|---|---|---|---|---|
| 6 | smith, bob | _LW | TOR | 2,000,000 | matched (Bob Smith, `LW`) |
| 7 | Doe, Jon | D | BOS | 5,000,000 | matched |
| 8 | Roe, Al | C,LW | NYR | 1,000,000 | matched |
| 9 | (none) | | | 500,000 | buyout line: pinned |
| 10 | Poe, Ed | G | EDM | 3,000,000 | matched |
| 11 | Coe, Cy | C | VAN | 4,000,000 | matched |
| 12 | | | | | blank |
| 13 | Loe, Lu | RW | CHI | =B2 | formula: pinned |

After the plan:
- 6 Coe, Cy (C, 4.0M)
- 7 Roe, Al (C,LW, 1.0M)
- 8 Smith, Bob (LW, 2.0M, tidied)
- 9 the buyout line (pinned)
- 10 Doe, Jon (D)
- 11 Poe, Ed (G)
- 12 blank
- 13 Loe, Lu (pinned, so not in order)

Changes: move Coe 11→6, move Roe 8→7, tidy Smith 6→8, move Doe 7→10, move Poe 10→11. PAYROLL is unchanged.
Re-planning the result gives no changes.

## 1. Alternatives

- **Whole-row moves (`moveDimension`) or `sortRange`.** Rejected:
  - Both carry or reshuffle cells the app may not read: a contact block beside the roster rows, column A labels.
  - `moveDimension` rewrites references to moved cells, and `sortRange` can't express C, LW, RW, D, G without a
    helper column.
  - Both break SPEC §4a's "every other cell is never written". The value rewrite is the mechanism the IR moves
    already use.
- **A separate "Tidy my tab" write path.** Rejected: it would duplicate the preview, digest, guard, protections,
  attempt records and read-back. The manual Update page already previews and confirms.
- **The automatic update doing the first rewrite.** Rejected: the owner asked for the one-time fix to be done before
  the app keeps the order, and a whole-tab rewrite should be previewed first.
- **Ordering by TTLTST within a position.** Rejected: it changes with every refresh, so rows would shuffle daily and
  the tab's own values couldn't show whether it is in order.

## 2. Phases

One task per phase, one commit each, a fresh developer session each, every phase green.

### Phase 1 (TO-1): the domain. Test first.

`src/fha/domain/sheet_update.py`:
- `plan_update(..., arrange: bool = False)`. With `arrange`, after today's fills:
  - tidy every matched row's name, position and team from its `Member`;
  - order the counted range around the pinned rows (§0.2, §0.3);
  - emit `move` / `tidy` changes and remap `added` to final rows.
- `arranged(rows, layout, roster) -> bool`: True when arranging would plan no edits.
- `Action` gains `move` and `tidy`, and the module docstring describes the order.
- `guard` is unchanged and must accept every arrangement edit.

Tests:
- The worked example.
- Hypothesis properties on synthetic tabs:
  - the counted range's multiset of four-cell values (after tidy) is preserved;
  - PAYROLL after equals PAYROLL before plus the roster edits' net;
  - pinned rows keep their cells;
  - arranging an arranged tab plans no edits (idempotent);
  - `guard` passes;
  - `arranged` agrees with "no edits".
- Multi-position players sort by their first position; an unknown position sorts last; ties in salary sort by name.
- Every refusal is unchanged with `arrange=False`, and existing tests pass untouched.

mutmut on `fha.domain.sheet_update*` (`rm -rf mutants` first). Treat every status other than `killed` as a
survivor and hand-check it.

### Phase 2 (TO-2): services and pages

- `services/sheet_update.py`:
  - `prepare_update` takes `arrange`, which the manual path sets True;
  - the write binds tidied rows' new keys, carrying `how` (§0.7);
  - the digest covers `arrange`.
- `services/sheet_auto.py`:
  - plans with `arrange = arranged(...)` on the tab as read;
  - the banner and log note, and skip code `tab_untidy` in `REASONS` (§0.5).
- `templates/sheet_update.html`: wording for `move` and `tidy` changes, the pinned rows' line, and the "Nothing to
  change" test unchanged in meaning (it follows `up_to_date`).
- `admin.py` / `admin.html`: the "Tidy my tab" line and link while the owner's bound tab isn't arranged.
- Tests:
  - the manual path writes a permute-only plan (not "Nothing to write");
  - the read-back passes, and binds a changed key with `confirmed` kept;
  - the automatic path doesn't arrange an unarranged tab, notes it, and arranges an arranged one after an add;
  - Admin's line.

  All tests use synthetic sheets (`tests/unit/league_sheet/sheets.py` helpers) and no network.

### Phase 3 (TO-3): docs

- SPEC §4a "Writing" and "Automatic update": the order, the pinned rows, the tidy, the manual path as the one-time
  fix, and the automatic path's rule.
- DECISIONS: a new dated entry "2026-12-10 — My tab is kept in position order" with §0 and §1.
- The plan's implementation notes.

Gates in every phase, run by developer before the commit. Quiet output: log to a file and print the summary and
failures only.

```
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy src scripts
uv run pytest --cov --cov-report=json < /dev/null && uv run python scripts/check_coverage.py
```

After merge, the owner runs the one-time tidy: Admin → Tidy my tab → preview → confirm. The operator tells him when
it's live.

## 3. Open questions

- **For the owner (sent with the plan; doesn't block the review):** does his tab hold anything else per player, in
  another column on the same row (contract years, notes), that should travel with the player when rows reorder?
  Default if not: §0.1 as written. If yes, the mechanism needs another look before TO-1.

## 4. Review triage

(TO-P1, to come.)

## 5. Implementation notes

(To come.)
