# Plan: keep my tab ordered C, LW, RW, D, G, and tidy its old rows

Status: **revised after TO-P1 (not ready, 8 findings, all accepted; triage in §4)**, 2026-12-10. Blocked on the owner's answer to §3 before TO-1; re-review (TO-P2) after the answer. The owner needs no review of plans.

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

- **Extra salary columns:** "Some tabs have extra seasons' salary columns beside the counted one, which are ignored"
  (`docs/DECISIONS.md:439-440`). The parser reads only the counted salary column.
- **Salaries are read rounded:** `_whole` does `round(number)` (`sources/league_sheet/parse.py:342-345`). The Sheets
  reader gets `effectiveValue` and `userEnteredValue` (`sources/league_sheet/sheets_api.py:28, 125-128`).
- **Skipped rows:** a range row with no name and a blank salary is skipped by the parser even if its position or
  team cell holds a formula or text (`parse.py:198-208`). Only `_free` (`parse.py:284-287`) checks every target cell
  is blank and formula-free. `guard` checks the row range and the columns, not the destination's contents
  (`domain/sheet_update.py:265-273`).

## 0. Decisions

1. **Mechanism: blocked on the owner's answer (TO-P1 F1).** Two candidates:
   - **A. Rewrite the four cells as values** (name, position, team, salary). This keeps SPEC §4a's contract: no row
     is inserted or deleted, column A and every other cell are never read or written, and it reuses the `CellEdit`,
     `guard` and `batchUpdate` path the IR moves use. **It is correct only if the owner's player rows hold nothing
     else per player**: no extra seasons' salary column, no note, and no formula that points at a player's cell.
     Otherwise that cell would silently stay with the row and end up beside a different player.
   - **B. Move whole rows** (`moveDimension`). It carries extra columns, formats and per-row formulas. It also moves
     anything beside the roster rows (a contact block) and rewrites references to moved cells. A SUM range whose
     first or last row moves can shrink or shift, which would corrupt PAYROLL. B needs its own plan and review.

   **QUESTION FOR PAUL** (sent with this revision): what is on his tab's player rows besides the name, position,
   team and salary cells? **Recommended:** A if there is nothing else. If there are other per-player columns, team-lead
   writes the B plan, or tidy-only with no reorder if B's risks are too high. The rest of this plan holds for A, and
   TO-1 doesn't start until the answer is in.
2. **The order** over the counted range (the PAYROLL range):
   - **group:** C, LW, RW, D, G, then no recognisable position. The group is the **first** position in the row's
     position cell, as written after the tidy, so a `C,LW` player sorts as C.
   - **within a group:** salary descending, then the casefolded name, then the original row.
   - The key uses only values on the tab after the write, never TTLTST. So an ordered tab plans no edits, and the
     preview and confirm plan the same thing.
   - Free rows go after the last player.
   - **The IR block is not reordered.**
3. **Where values may go (F2).** The order writes only into these **slots**:
   - rows the parser returned as movable player rows (named, not pinned);
   - `layout.blank_rows` (verified by `_free`: every target cell is blank and formula-free);
   - rows the base plan frees (drops, moves to IR).

   Every other range row is untouched, including a row the parser skipped because it has no name and no salary but
   has a formula or text in another target cell. The players fill the slots in row order, and the slots left over
   are cleared. The domain gets the row set from the parser, so it never picks a destination the parser didn't
   check.
4. **Pinned rows are never written (F2, F3).** A pinned row is neither moved nor tidied:
   - a row with **no name** (a salary line, a buyout);
   - a row with a **formula** in any of its four cells (`has_formula`), counted or IR;
   - a named row whose salary holds **no number** (`???`);
   - a row whose salary isn't a **whole number of dollars** (F3). The parser keeps the exact amount beside the
     rounded one (`TabRow.salary_exact`), and a row whose exact amount differs from the whole dollars is pinned. Cap
     hits are whole dollars, so this should be rare. Pinning means a rewrite can never round one away, and the
     read-back never has to compare fractions.

   Pinned rows never refuse the plan. The preview lists each one with its reason ("row 14 stays: it holds a
   formula"). A pinned row breaks the order around it; that is accepted.

   The base plan's existing refusals are unchanged: a drop or IR move of a formula row or a row with no salary
   number still refuses (`_unmovable`, the drop-formula check). A fractional-salary row that must move to or from
   IR is refused the same way: "row N's salary isn't whole dollars: move it by hand".
5. **Tidy.** For each **matched, unpinned** row, counted or IR, the name, position and team cells are rewritten the
   way the app writes an added player:
   - the name is `sheet_name(member)`, "Last, First" from Yahoo (never by title-casing the cell);
   - the position is `member.position` (`display_position`, so `_LW` becomes `LW`);
   - the team is `member.team`.

   The salary is never changed by the tidy. A moved row's salary is copied whole, and only whole-dollar rows move
   (§0.4).
6. **Unmatched rows when arranging (F4).** In an arranging plan, a named row matched to no roster player is a drop
   only when it is **identified**: its stored row binding names a player who has left the roster. This is the rule
   the automatic path's drop guard already applies (`_unidentified_drops`, `services/sheet_auto.py:168-187`).
   - An unidentified unmatched row is **left as it is**: not cleared, not tidied, and pinned for the order. The
     preview lists it: "row N (smith bob): no roster player matches; left as is. Confirm it in Admin, or tick 'drop
     this row'". A tick makes it a drop, as for review rows today.
   - So a messy row can't become a drop plus an add with a new salary without the owner choosing it.
   - If that leaves an add with no free row, the plan refuses as today ("no free blank row").
   - The roster-sync drops of the existing non-arranging path are unchanged.
7. **Binding keys (F5).**
   - Before anything is sent, the plan computes each final row's `row_key` (name + position group) for every named
     row in the counted range and the IR block: moved, tidied, added and untouched.
   - If two final rows would share a key, the plan **refuses** and names both rows. Two players with one normalized
     name and group can't be told apart by key (`league_sheet.py:295-306`).
   - The plan carries `rebinds: tuple[(key, player_id, how), ...]`: one for each tidied row whose key changes, with
     the source binding's `how` (`confirmed` stays confirmed), and one for each add (`written`).
   - `rebinds` is part of the plan, so the signed digest covers it.
   - The write stores them through `bind_written_rows`, extended to take entries. `_added_keys` is replaced by
     `plan.rebinds`, so duplicate keys can't hide in a dict.
8. **When it runs (F6, F7).**
   - **The manual "Update my tab"** always arranges (tidy + order). It is the one-time fix: Admin shows a **"Tidy my
     tab"** line linking to it until the owner has confirmed one arranged write.
   - That confirmation is stored. After a verified, written manual arranged write, the app saves `arranged_since`
     (the date) with the tab binding, and clears it when the tab's binding changes (`bind_tab`).
   - **The automatic update arranges only when `arranged_since` is set.** Until then it plans as today, with roster
     edits only, and a written banner and log entry carry the note "Your tab hasn't been tidied yet: Admin → Tidy my
     tab". So it never makes the first rewrite.
   - After the first manual tidy, it keeps the order even when Yahoo changes a player's position or team: an explicit
     flag, not a "looks arranged" test (F6).
   - There is no `tab_untidy` skip code. An automatic check with nothing to write still logs nothing, as today (F8).
   - **One mode per write, carried through.** The mode (`arrange`) is decided once per write:
     - the manual GET and POST use True;
     - the automatic path uses the flag as read at the start of its check, and the flag is re-checked in
       `before_write`.
   - That mode is passed to:
     - the stored-sheet pre-check;
     - the fresh-read plan;
     - the final recomputation in `write_update`;
     - the digest (the mode is hashed);
     - the read-back's `prepare_update`. Its "nothing left to change" uses the same mode, so leftover ordering work
       fails the read-back.
   - The `up_to_date` early return (`services/sheet_update.py:328`) stays correct because move and tidy are
     `changes` (§0.9).
9. **Changes.** `Action` gains `"move"` (a player's cells change row) and `"tidy"` (a row's text is rewritten,
   `to_row` is the final row). A drop, add or IR move keeps its own kind, with `to_row` set to the final row.
   `Change.from_row` stays the row as read; the drop guard depends on it. `plan.added` holds final rows.
10. **Unchanged:** every other refusal and check in SPEC §4a, including shape, cap, review rows, slot counts,
    protections, the 35-second budget and the fresh roster read on the automatic path.

### Worked example (mechanism A)

Counted rows 6–13 and IR block 15–16. The tab as read, all salaries whole dollars:

| Row | Name | Pos | Team | Salary | Note |
|---|---|---|---|---|---|
| 6 | smith, bob | _LW | TOR | 2,000,000 | matched (Bob Smith, `LW`) |
| 7 | Doe, Jon | D | BOS | 5,000,000 | matched |
| 8 | Roe, Al | C,LW | NYR | 1,000,000 | matched |
| 9 | (none) | | | 500,000 | buyout line: pinned |
| 10 | Poe, Ed | G | EDM | 3,000,000 | matched |
| 11 | Coe, Cy | C | VAN | 4,000,000 | matched |
| 12 | | | | | blank (`_free`) |
| 13 | Loe, Lu | RW | CHI | =B2 | formula: pinned |

The slots are 6, 7, 8, 10, 11 and 12. After the plan:

| Row | Name | Pos | Salary | Note |
|---|---|---|---|---|
| 6 | Coe, Cy | C | 4.0M | |
| 7 | Roe, Al | C,LW | 1.0M | |
| 8 | Smith, Bob | LW | 2.0M | tidied |
| 9 | the buyout line | | | pinned |
| 10 | Doe, Jon | D | | |
| 11 | Poe, Ed | G | | |
| 12 | | | | blank |
| 13 | Loe, Lu | RW | | pinned |

Changes:
- move Coe 11→6;
- move Roe 8→7;
- tidy Smith 6→8;
- move Doe 7→10;
- move Poe 10→11.

PAYROLL is unchanged, and re-planning the result gives no changes. If Smith's key had changed ("smith, bob" plus a
blank position), `rebinds` would carry his new key with the old `how`.

## 1. Alternatives

- **Whole-row moves (`moveDimension`) or `sortRange`.** Mechanism B (§0.1). It's the fallback if the rows hold
  other per-player cells.
  - Both move cells the app may not read.
  - `moveDimension` rewrites references, including a SUM range's endpoints.
  - `sortRange` can't express C, LW, RW, D, G without a helper column.
- **A separate "Tidy my tab" write path.** Rejected: it would duplicate the preview, digest, guard, protections,
  attempt records and read-back.
- **A "looks arranged" test to switch the automatic upkeep on.** Rejected after TO-P1 F6:
  - an add or a Yahoo position change would turn it off;
  - an old tab sorted by `_C`/`_LW` labels could look ordered and be tidied unprompted.

  An explicit stored flag set by the owner's confirmed tidy has neither problem.
- **The automatic update making the first rewrite.** Rejected: the owner wants the one-time fix first, and a
  whole-tab rewrite should be previewed.
- **Ordering by TTLTST within a position.** Rejected: it changes daily, and the tab's own values couldn't show
  whether it is in order.
- **Carrying fractional salaries exactly instead of pinning them.** Rejected for now: it needs a float path through
  `CellValue`, the writer and the read-back, for amounts that cap hits shouldn't have.

## 2. Phases

One task per phase, one commit each, a fresh developer session each, every phase green. **TO-1 starts only after the
owner answers §3 and the mechanism is settled.**

### Phase 1 (TO-1): the parser and the domain. Test first.

- **`sources/league_sheet/parse.py`:**
  - `SheetRow` gets `salary_exact: float | None` (the number as read);
  - the layout's slot set comes from parsed movable rows plus `_free` rows. Skipped rows are never slots.
- **`domain/sheet_update.py`:** `plan_update(..., arrange: bool = False, bindings=...)`. With `arrange`:
  - the unidentified-unmatched rule (§0.6);
  - after the base fills: tidy unpinned matched rows, order the slots (§0.2–§0.4), the final-key collision check and
    `rebinds` (§0.7), `move`/`tidy` changes, and `added` remapped (§0.9);
  - every existing refusal is unchanged with `arrange=False`, and existing tests pass untouched.
- **Tests (parser-backed, on synthetic grids):**
  - the worked example;
  - a skipped row holding a position formula is never written;
  - a matched IR row holding a formula isn't tidied;
  - a fractional salary pins its row, and refuses an IR move;
  - two confirmed players whose final keys collide refuse;
  - an unidentified unmatched row is left as is and listed, an identified one is dropped, and a ticked one is
    dropped;
  - multi-position, unknown position, and ties in salary.
- **Hypothesis properties:**
  - every individual unpinned salary and four-cell tuple is preserved (one player's cells end in one slot);
  - pinned and non-slot rows are never edited;
  - PAYROLL after equals PAYROLL before plus the roster edits' net;
  - arranging twice gives no edits;
  - `guard` passes.
- **mutmut** on `fha.domain.sheet_update*` (`rm -rf mutants` first). Treat every status other than `killed` as a
  survivor and hand-check it.

### Phase 2 (TO-2): services and pages

- **`services/sheet_update.py`:**
  - one `arrange` mode per write, through the GET, the POST, the final recomputation, the digest and the read-back
    (§0.8);
  - `rebinds` stored after a verified write;
  - `arranged_since` set after a verified manual arranged write.
- **`services/league_sheet.py`:** `bind_written_rows` takes entries; `bind_tab` clears `arranged_since`.
- **`services/sheet_auto.py`:**
  - the mode from `arranged_since`, re-checked in `before_write`;
  - the not-yet-tidied note on written results.
- **`templates/sheet_update.html`:** wording for `move` and `tidy`, the pinned and left-as-is rows.
- **`_sheet_auto_result.html`:** the note on a written banner (F8).
- **`admin.py` / `admin.html`:** the "Tidy my tab" line until `arranged_since` is set.
- **Tests:**
  - a manual permute-only confirm writes (not "Nothing to write");
  - a change between preview and confirm is refused by the digest;
  - the read-back fails on leftover order and passes on a clean arranged write;
  - rebinds keep `confirmed`;
  - the automatic path before the flag writes roster edits only, with the note;
  - after the flag it keeps the order after an add, a drop that leaves a hole, and a Yahoo position change;
  - the flag is cleared on a rebind of the tab.

  All tests use synthetic sheets, with no network.

### Phase 3 (TO-3): docs

- **SPEC §4a** "Writing" and "Automatic update": the order, slots, pinned rows, tidy, unidentified unmatched rows,
  the key check, the flag, and the mechanism chosen.
- **DECISIONS:** a new dated entry, "My tab is kept in position order", with §0 and §1.
- The plan's implementation notes.

Gates in every phase, run by developer before the commit. Quiet output: log to a file and print the summary and
failures only.

```
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy src scripts
uv run pytest --cov --cov-report=json < /dev/null && uv run python scripts/check_coverage.py
```

After the merge, the owner runs the one-time tidy (Admin → Tidy my tab → preview → confirm). The operator tells him
when it's live.

## 3. Open questions

- **For the owner (blocks TO-1):** what is on his tab's player rows besides the name, position, team and salary
  cells? For example: another season's salary column, notes, or anything to the right of the roster rows. **Recommended
  if there is nothing else:** mechanism A as written.

## 4. Review triage

TO-P1 (quality-mgr, 2026-12-10, at `b6dfb60`): **not ready**, 8 findings (5 High, 2 Medium, 1 Low). team-lead
checked each one against the code. Report: `fha-team/docs/reports/TO-P1-quality-mgr.md`; the log is on PR #36.

| # | Severity | Finding | Checked | Resolution |
|---|---|---|---|---|
| F1 | High | The four-cell rewrite would leave other per-player cells (extra seasons' salaries, notes, formulas) with the row. | Confirmed: `DECISIONS.md:439-440` records extra seasons' salary columns on some tabs. The writer sends `userEnteredValue` for the four cells only. | **Accepted.** §0.1 is blocked on the owner's answer (§3). Mechanism A applies only if the rows hold nothing else; B needs its own plan. |
| F2 | High | Destinations must be verified (a skipped row can hold a formula in position or team), and pinning must cover the tidy too. | Confirmed: `parse.py:205` skips on no name and a blank salary; only `_free` checks every target cell. | **Accepted.** §0.3 limits slots to parsed movable rows, `_free` rows and freed rows. §0.4 means pinned rows are never moved or tidied, IR included. Parser-backed tests. |
| F3 | High | Rounded salaries: a swap could change fractional amounts while PAYROLL still agrees. | Confirmed: `_whole` rounds (`parse.py:342-345`). The read-back compares parsed values. | **Accepted.** §0.4 pins a row whose exact amount isn't whole dollars (`salary_exact`), and an IR move of one refuses. Exact carrying is rejected for now (§1). |
| F4 | High | Tidy can clear a messy unmatched row and re-add the player with the incoming AAV. | Confirmed: unmatched → drop (`sheet_update.py:175`); add → `_new_row` with `m.aav`. | **Accepted.** §0.6: when arranging, only identified drops (bound to a player who left) are cleared; others are left as is and listed, or ticked. |
| F5 | High | Final binding keys can collide; carrying `how` through a dict loses entries. | Confirmed: one binding per key (`league_sheet.py:383`); `_added_keys` builds a dict. | **Accepted.** §0.7: a final-key collision check refuses; `rebinds` is a list in the plan, covered by the digest. |
| F6 | Medium | `arranged` as "no edits" is false exactly when an add arrives; Yahoo metadata changes would switch upkeep off. | Confirmed by reading `plan_update`'s add path. | **Accepted.** §0.8: an explicit `arranged_since` flag, set by the owner's confirmed manual tidy and cleared on rebind, replaces the predicate. |
| F7 | Medium | The mode must be carried through the final recomputation and the read-back. | Confirmed: `services/sheet_update.py:322, 328, 636` call `prepare_update` without a mode. | **Accepted.** §0.8 decides the mode once per write and passes it through every call and the digest. |
| F8 | Low | The written banner doesn't render `reason`, and log dedup is consecutive only. | Confirmed: `_sheet_auto_result.html:3-6`, `sheet_auto.py:139`. | **Accepted.** The note is added to the written banner and log. The `tab_untidy` skip is dropped, since the flag makes it unnecessary. |

## 5. Implementation notes

(To come.)
