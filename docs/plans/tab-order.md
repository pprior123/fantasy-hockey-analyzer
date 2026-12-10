# Plan: keep my tab ordered C, LW, RW, D, G, and tidy its old rows

Status: **draft v3**, 2026-12-10, redesigned after TO-P1 and TO-P2 (both not ready) and the strategy check TO-S1 (sound with changes); triage in §4. Waiting for the owner's answer on incoming references (§3) and quality-mgr's full review (TO-P3). The owner needs no review of plans.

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
- The lost-answer check `_landed` calls `prepare_update`, which matches rows and can persist bindings
  (`services/sheet_update.py:590-608`).
- The automatic pre-check returns early when the stored plan has no changes (`services/sheet_auto.py:324-325`).
- The tab binding document is `{"entries": {title: team_key}}`, keyed by the tab's title
  (`services/league_sheet.py:175`). The tab's Google ID is parsed (`ParsedTab.sheet_id`, `models.py:52`).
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

0. **Why v3.** v1 and v2 made ordering part of every roster-sync write. Two reviews found 8 problems each, and the
   High count rose, because ordering met drops, adds, unmatched rows and IR moves in one plan. v3 keeps **roster
   sync exactly as it is** and adds **arranging** as a separate plan kind, which runs only on a tab already in sync.
1. **Mechanism: rewrite the four cells as values.** No row is inserted, deleted or moved as a whole. Column A and
   every other cell are never read or written. This is SPEC §4a's contract.
   - The owner's answer (2026-12-10): his player rows hold "just the four" cells.
   - **Prerequisite for turning arranging on (TO-P2 F1, TO-S1 point 1):** the owner confirms that no formula in the
     sheet points at a single player cell on his tab. PAYROLL's SUM over the range and the summary's CAP and
     PAYROLL references are fine. Until he answers, TO-1 can be built, but the entry points aren't enabled
     (§2 phase 4 waits).
2. **A separate pure planner, `plan_arrange(rows, layout, roster, bindings) -> ArrangePlan`.** `plan_update`, its
   refusals and its tests are untouched. `ArrangePlan` has `changes`, `edits`, `refusals`, `rebinds` and `kind =
   "arrange"`. Its changes are `move` (a player's four cells change row) and `tidy` (a row's text is rewritten,
   possibly moved too).
3. **Preconditions** (all from **one fresh read**; otherwise there's no plan, only the reason, shown on the page):
   - **In sync:** `plan_update` on the same read and roster has no changes and no refusals. If it has changes:
     "Update your tab first", with a link. If it has refusals, the sync page shows them.
   - **Every named row in the counted range and the IR block is matched, each to a distinct player.**
     - An unmatched or review row gives "Row N needs a match: confirm it in Admin" (TO-S1 point 2), never "update
       first": a sync could turn a typo into a drop plus an add.
     - Two rows on one player give the same message for both rows.
   - **Four distinct recognised columns** (name, position, team, salary). Otherwise: "your tab's position or team
     column isn't recognised" (TO-P2 F2).
   - **No formula** in any parsed cell of the counted range or the IR block. Otherwise: "row N holds a formula".
   - **Every named row's salary is an exact whole number of dollars**, from the parser's new `salary_exact` (the
     number as read). Absent (`???`, text) or fractional amounts refuse: "row N's salary isn't a whole-dollar
     number" (TO-P2 F3, TO-S1 point 1).
   - **The final keys:** every final named row's `row_key` (name + position group) is distinct. Each one is either
     unbound, or bound to that same player. A key stored for a different player refuses: "row N would read as
     <stored player>". (TO-P2 F5.)
4. **What arranging does:**
   - **Tidy:** each matched row's name, position and team are rewritten as the app writes them: `sheet_name(member)`,
     `member.position`, `member.team`. The salary is never changed.
   - **Order, counted range only:** C, LW, RW, D, G, then rows with no recognisable position.
     - The group is the first position in the tidied position cell (`C,LW` sorts as C).
     - Within a group: salary descending, then the casefolded name, then the original row.
   - **Slots (destinations):** the matched counted rows plus the `layout.blank_rows` that `_free` verified (every
     target cell blank and formula-free). Rows the parser skipped are never written (TO-P2 F2, TO-S1 point 1).
   - **Pinned:** only nameless salary lines (buyouts). They aren't slots and keep their place.
   - **Fill:** players take the slots in row order, and leftover slots are blank, so blank rows end up after the
     players.
   - **IR block:** tidied in place, not reordered.
   - **Rebinds:** one per row whose `row_key` changes, carrying the player and the source binding's `how`. They are
     part of the plan and covered by the digest.
   - An arranged tab plans no edits (idempotent).
5. **Consent: "Keep my tab in order", per tab binding** (TO-P2 F6/F7, TO-S1 point 2).
   - Stored as `{tab title, sheet_id (Google's tab ID), team_key, since}` in the league-sheet storage, beside the
     tab bindings.
   - It is valid only while the owner's tab binding has the same title and team **and** the fresh read's tab has
     the same `sheet_id`. A tab recreated with the same title doesn't inherit it. `bind_tab` clears it.
   - **Turned on only by a signed confirm on the Tidy page:**
     - with edits: "Tidy and keep in order" writes them, and consent is saved after the verified write;
     - with none: "Keep in order" saves consent with no Google write, after re-reading and re-planning to the same
       signed digest (TO-P2 F7).
   - **Turned off** by an Admin switch.
   - The automatic path re-checks consent in `before_write` and in the last callback before the batch is sent
     (`sheet_auto.py:358`).
6. **Manual path: Admin → "Tidy my tab"** (`/admin/sheet/tidy`).
   - **The preview:** a fresh read, the preconditions (or their reasons), the changes (moves and tidies), the
     pinned lines, and the cells.
   - **The confirm** goes through the existing pipeline: signed digest (it covers `kind`, `rebinds` and the tab's
     `sheet_id`), attempt record, guard, protections, one `batchUpdate`, read-back.
     - **Read-back:** a fresh parse; every edited cell holds its new value; PAYROLL is unchanged; and re-planning
       the arrange **with the approved rebinds in memory** gives no changes and no refusals (TO-S1 point 3).
     - Rebinds are persisted only after that check passes, and only while the binding is still current.
     - **Lost answer:** check the fresh cell values directly, with no matching and no binding writes (TO-S1
       point 3). `_landed` gets a value-only variant for both kinds.
7. **Automatic path** (TO-S1 point 4):
   - **With consent:** the stored-sheet fast path no longer ends the check when sync has no changes. An arranged
     stored sheet still ends it, since its order is visible in the stored values. An unarranged one goes on to a
     fresh read.
   - **One batch per check.**
     - Sync goes first, unchanged. If it writes or refuses, that's the check.
     - Only when sync has nothing to write does it plan the arrange, from the fresh read. It writes if the plan is
       clean, and logs a skip with the reason otherwise (e.g. "row 12 needs a match").
   - **The trade-off:** after a roster change the order comes back at the next check with no sync work. Frequent
     roster changes can delay it. Recorded in DECISIONS.
   - Any unresolved attempt, of either kind, blocks both, as today.
   - With the switch off, nothing changes, fast path included.
   - Banner and log: "Ordered your tab: N rows moved" or the reason.
8. **Unchanged:** roster sync, its plan, refusals, digest and checks, and SPEC §4a's other rules.

### Worked example

Counted rows 6–13, IR block 15–16. Every row is matched and in sync; all salaries are whole dollars, with no
formulas.

The tab as read:
- 6 smith, bob, `_LW`, TOR, 2.0M
- 7 Doe, Jon, D, 5.0M
- 8 Roe, Al, `C,LW`, 1.0M
- 9 (no name), 0.5M: a buyout, pinned
- 10 Poe, Ed, G, 3.0M
- 11 Coe, Cy, C, 4.0M
- 12 blank (`_free`)
- 13 Loe, Lu, RW, 0.75M

The slots are 6, 7, 8, 10, 11, 12 and 13. After:
- 6 Coe (C)
- 7 Roe (C,LW)
- 8 Smith, Bob (LW, tidied)
- 9 the buyout
- 10 Loe (RW)
- 11 Doe (D)
- 12 Poe (G)
- 13 blank

Changes: move Coe 11→6, Roe 8→7, Loe 13→10, Doe 7→11 and Poe 10→12, and tidy Smith 6→8. PAYROLL is unchanged, and
re-planning gives none.

## 1. Alternatives

- **Ordering inside every roster-sync write** (v1, v2). Rejected after TO-P1 and TO-P2, for the reasons in §0.0.
- **Whole-row moves (`moveDimension`) or `sortRange`.** Rejected: they move cells the app may not read and rewrite
  references, and `sortRange` can't express this order.
- **Pinning rows with formulas, `???` or fractional salaries** (v2). Rejected: refusing with the row named is
  simpler and costs only the ordering. The owner fixes the row, or leaves the tab unordered.
- **"Leave an unmatched row as is" (the relay).** Rejected as unsafe while arranging: a kept typo row beside an add
  lists one player twice and counts his salary twice (TO-P2 F4). The row goes to Admin's match review first; the
  smarter-match work (PR #37) makes that easier.
- **A switch without a signed preview.** Rejected: the first permutation must be seen first (TO-S1 point 2).

## 2. Phases

One task per phase, one commit each, a fresh developer session each, every phase green. Split at the data and
planner boundary (TO-P2 F8).

1. **TO-1: `row_key` to `domain/`, and `salary_exact`.**
   - Move the key's definition (`services/free_agents.py:42-45`) into `domain/names.py` (or `domain/sheet_keys.py`).
     The service re-exports it, so behaviour is unchanged.
   - The parser's `SheetRow.salary_exact: float | None` (the number as read). The stored codec is unchanged, so a
     stored row has none.
   - Parser-backed tests: whole, fractional, text and blank amounts. The stored round trip leaves it None.
   - Dormant: nothing uses it yet.
2. **TO-2: `plan_arrange`, pure, test-first.**
   - The preconditions, tidy, slots, order, pinned lines, final-key check and rebinds (§0.3–§0.4).
   - Tests:
     - the worked example;
     - each refusal, with the row named;
     - a skipped row with a position formula is never written;
     - two players whose final keys collide;
     - a stored key for another player;
     - `C,LW`, an unknown position, and salary ties.
   - Hypothesis properties:
     - each player's four cells end up in exactly one slot;
     - pinned lines and non-slot rows are never edited;
     - PAYROLL is unchanged;
     - arranging twice gives no edits;
     - `guard` passes.
   - mutmut on the new module and any `domain` module touched (`rm -rf mutants` first). Treat every status other
     than `killed` as a survivor and hand-check it.
3. **TO-3: the manual Tidy page and consent.**
   - The route, template, preview and confirm, with `kind` in the digest.
   - The read-back with in-memory rebinds, then persisting them.
   - The value-only lost-answer check.
   - Consent storage and validity (§0.5), the zero-edit "Keep in order", the Admin switch (off), `bind_tab`
     clearing it.
   - Tests:
     - a permute-only confirm writes;
     - a change between preview and confirm is refused;
     - a lost reply leaves bindings untouched;
     - a rebind during the write;
     - a recreated tab (new `sheet_id`) has no consent;
     - zero-edit consent.
4. **TO-4: the automatic path.** §0.7: the fast path with consent, one batch per check, the re-checks, the log and
   banner.
   - Tests:
     - the switch off is unchanged;
     - with it on: sync first, then arrange at the next check;
     - a refusal is logged;
     - consent withdrawn mid-check;
     - an unresolved attempt blocks.
   - The Admin "Tidy my tab" link is enabled only once the owner has answered §3.
5. **TO-5: docs.**
   - SPEC §4a: "Arranging my tab" and the automatic path.
   - DECISIONS: a new dated entry with §0, §1 and the trade-off.
   - The plan's notes.

Gates in every phase, run by developer before the commit. Quiet output: log to a file and print the summary and
failures only.

```
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy src scripts
uv run pytest --cov --cov-report=json < /dev/null && uv run python scripts/check_coverage.py
```

After the merge, the owner opens Admin → Tidy my tab, checks the preview and confirms.

## 3. Open questions

- **For the owner (blocks enabling the entry points, not building):** does any formula anywhere in the league sheet
  (another tab, the summary) point at a single player's cell on your tab, rather than your PAYROLL total? Asked
  2026-12-10.

## 4. Review triage

### TO-P1 (v1)

TO-P1 (quality-mgr, 2026-12-10, at `b6dfb60`): **not ready**, 8 findings (5 High, 2 Medium, 1 Low). team-lead
checked each one against the code. Report: `fha-team/docs/reports/TO-P1-quality-mgr.md`; the log is on PR #36.

| # | Severity | Finding | Checked | Resolution |
|---|---|---|---|---|
| F1 | High | The four-cell rewrite would leave other per-player cells (extra seasons' salaries, notes, formulas) with the row. | Confirmed: `DECISIONS.md:439-440` records extra seasons' salary columns on some tabs. The writer sends `userEnteredValue` for the four cells only. | **Accepted.** The owner was asked, and answered "just the four" (2026-12-10). Mechanism A was chosen (§0.1). |
| F2 | High | Destinations must be verified (a skipped row can hold a formula in position or team), and pinning must cover the tidy too. | Confirmed: `parse.py:205` skips on no name and a blank salary; only `_free` checks every target cell. | **Accepted.** §0.3 limits slots to parsed movable rows, `_free` rows and freed rows. §0.4 means pinned rows are never moved or tidied, IR included. Parser-backed tests. |
| F3 | High | Rounded salaries: a swap could change fractional amounts while PAYROLL still agrees. | Confirmed: `_whole` rounds (`parse.py:342-345`). The read-back compares parsed values. | **Accepted.** §0.4 pins a row whose exact amount isn't whole dollars (`salary_exact`), and an IR move of one refuses. Exact carrying is rejected for now (§1). |
| F4 | High | Tidy can clear a messy unmatched row and re-add the player with the incoming AAV. | Confirmed: unmatched → drop (`sheet_update.py:175`); add → `_new_row` with `m.aav`. | **Accepted.** §0.6: when arranging, only identified drops (bound to a player who left) are cleared; others are left as is and listed, or ticked. |
| F5 | High | Final binding keys can collide; carrying `how` through a dict loses entries. | Confirmed: one binding per key (`league_sheet.py:383`); `_added_keys` builds a dict. | **Accepted.** §0.7: a final-key collision check refuses; `rebinds` is a list in the plan, covered by the digest. |
| F6 | Medium | `arranged` as "no edits" is false exactly when an add arrives; Yahoo metadata changes would switch upkeep off. | Confirmed by reading `plan_update`'s add path. | **Accepted.** §0.8: an explicit `arranged_since` flag, set by the owner's confirmed manual tidy and cleared on rebind, replaces the predicate. |
| F7 | Medium | The mode must be carried through the final recomputation and the read-back. | Confirmed: `services/sheet_update.py:322, 328, 636` call `prepare_update` without a mode. | **Accepted.** §0.8 decides the mode once per write and passes it through every call and the digest. |
| F8 | Low | The written banner doesn't render `reason`, and log dedup is consecutive only. | Confirmed: `_sheet_auto_result.html:3-6`, `sheet_auto.py:139`. | **Accepted.** The note is added to the written banner and log. The `tab_untidy` skip is dropped, since the flag makes it unnecessary. |

### TO-P2 (v2, quality-mgr, 2026-12-10, at `3c165e1`): not ready, 8 findings (6 High, 1 Medium, 1 Low)

team-lead checked each against the code. The log is on PR #36. All are accepted; v3's redesign resolves or removes
them:

| # | Severity | Finding | Resolution in v3 |
|---|---|---|---|
| F1 | High | Incoming row references are not yet checked. | §0.1: the owner's answer is a prerequisite for enabling (§3). |
| F2 | High | Require four distinct columns; settle whether base drops may clear pinned rows. | §0.3 refuses without four columns. There are no drops in an arrange plan, and pinned rows are only nameless lines. |
| F3 | High | Exact salary through storage and planning. | §0.3: `salary_exact` from a fresh read only; absent or fractional refuses; the codec is unchanged. |
| F4 | High | A kept unmatched row plus an add is a duplicate charge; drops must be distinct. | §0.3: arranging needs every row matched to a distinct player and sync clean, so there are no adds or drops. |
| F5 | High | Stored destination keys; rebinds versus read-back. | §0.3: the final-key check covers stored bindings. §0.6: verify with in-memory rebinds, then persist. |
| F6 | High | Consent scoped to the tab binding and re-checked before sending. | §0.5: title, `sheet_id` and team, cleared by `bind_tab`, re-checked in both callbacks. |
| F7 | Medium | A tab that needs no edits can't opt in. | §0.5: a zero-edit signed "Keep in order". |
| F8 | Low | Split at the data and planner boundary. | §2: five phases, with `row_key` moved to the domain first. |

### TO-S1 (strategy check, quality-mgr, 2026-12-10): sound with changes, 4 points, all accepted

1. Destinations, refusing absent or fractional salaries, a fresh parse, and the references answer as a
   prerequisite: §0.1, §0.3, §0.4.
2. Unmatched rows go to "needs a match", never "update first". Consent per tab ID and binding, from a signed
   preview, zero edits included: §0.3, §0.5.
3. Rebinds are verified with the approved mappings and persisted after; the lost-answer check reads values only:
   §0.6.
4. The automatic fast path with consent, the lag trade-off, actionable refusals: §0.7.

## 5. Implementation notes

(To come.)
