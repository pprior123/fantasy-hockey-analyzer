# Plan: keep my tab ordered C, LW, RW, D, G, and tidy its old rows

Status: **implemented, arranging on (TO-6)**, 2026-12-10; plan approved as v3.4 (§0.9 after the strategy check TO-S2, sound with changes, 4 points folded in). Redesigned after TO-P1 and TO-P2 (both not ready) and the strategy check TO-S1 (sound with changes); TO-P3 (not ready, 7 findings) is folded in. TO-P4 (ready with changes, 1 High) adds phase TO-3a, conditional binding writes. Triage in §4. The owner's answer on formulas (§3) met the enabling prerequisite; TO-6 turned arranging on. The owner needs no review of plans.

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
   - **Prerequisite met (the owner, 2026-12-10, 08:02 PST):** "in my league sheet there is only total salary
     calculation that would point at a player's cells." That is PAYROLL's sum over the whole range, which arranging
     leaves unchanged (every slot is inside it). Recorded in DECISIONS.
   - **Prerequisite for turning arranging on (TO-P2 F1, TO-S1 point 1, TO-P3 F1):** the owner confirms that no
     formula in the sheet depends on **which row** a player is in on his tab. That covers a single player's cell, a
     SUM over some specific player rows, and a positional lookup (INDEX/OFFSET/VLOOKUP into his rows). PAYROLL's SUM
     over the whole range and the summary's CAP and PAYROLL references are fine.
   - **Enforced in code:** the module constant `ARRANGE_ENABLED`, `True` since TO-6 (after the owner's yes, §3,
     recorded in DECISIONS). Every entry point checks it server-side: the Tidy preview and confirm, the zero-edit
     consent, and the automatic arrange step. Set to False, they all refuse ("ordering isn't enabled yet").
2. **A separate pure planner, `plan_arrange(rows, layout, roster, bindings) -> ArrangePlan`.** `plan_update`, its
   refusals and its tests are untouched. `ArrangePlan` has `changes`, `edits`, `refusals`, `rebinds` and `kind =
   "arrange"`. Its changes are `move` (a player's four cells change row) and `tidy` (a row's text is rewritten,
   possibly moved too).
3. **Preconditions** (all from **one fresh read**; otherwise there's no plan, only the reason, shown on the page):
   - **In sync:** `plan_update` on the same read and roster has no changes and no refusals. If it has changes:
     "Update your tab first", with a link. If it has refusals, the sync page shows them.
     - **Who checks it (TO-P3 F7):** a service step, `prepare_arrange`, reads the sheet once and fetches the Yahoo
       roster fresh (as the manual sync confirm does). It runs the full, unticked `plan_update` (with its payroll,
       cap and slot arguments), then calls `plan_arrange` with exactly those rows and that roster. The pure planner
       receives the sync result's verdict.
     - **The message order:** "row N needs a match" comes before "update your tab first". Today an unmatched row is
       a sync drop, so a typo would otherwise look like a roster change.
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
   - **Every matched player gets exactly one output row with a usable name:** `sheet_name(member)` non-empty and a
     non-empty normalized name. A missing Yahoo name refuses: "<player id>'s name is missing from Yahoo" (TO-P3 F5).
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
   - **IR block:** tidied in place, not reordered. **IR slots are fixed (the owner, 2026-12-10: "order doesn't
     matter except for IR slots"):** arranging never moves a player into, out of or between IR rows, and never
     moves a counted player into an IR row; the slots are counted rows and the range's `blank_rows` only, never
     `empty_ir_rows`. A player goes to or from IR only by roster sync, from his Yahoo status, and arranging runs
     only when sync has nothing to do (§0.3). The IR block sits right below the PAYROLL range, outside it
     (`parse.py:249` `_ir_block`; SPEC §4a), which matches the owner's "IR shouldn't be included in total salary
     calc" (2026-12-10): crossing that boundary changes his payroll, so only sync may do it. Arranging never writes
     the IR label cells (column A), so the block and the totals are unchanged.
   - **Rebinds:** one per row whose `row_key` changes, carrying the player and the source binding's `how`. They are
     part of the plan and covered by the digest.
   - An arranged tab plans no edits (idempotent).
5. **Consent: "Keep my tab in order", per tab binding** (TO-P2 F6/F7, TO-S1 point 2).
   - Stored as `{spreadsheet, tab title, sheet_id (Google's tab ID), team_key, binding_rev, since}` in the
     league-sheet storage, beside the tab bindings (TO-P3 F3).
     - `spreadsheet` is a SHA-256 of the spreadsheet ID (`LEAGUE_SHEET_ID`), so the ID itself is never stored
       twice.
     - `binding_rev` is a counter in the tab-bindings document that `bind_tab` increments on every bind and unbind.
   - It is valid only while all of these still hold at the time of use: the configured spreadsheet's hash, the
     owner's binding's title, team and `binding_rev`, and the fresh read's `sheet_id`.
     - A recreated tab, a different spreadsheet, or an unbind and rebind of the same team voids it.
     - The signed preview covers the same identities, so an old confirm can't restore consent after the binding
       changed.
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
   - **The confirm** goes through the existing pipeline: signed digest (it covers `kind`, `rebinds`, the
     spreadsheet hash, `sheet_id` and `binding_rev`), attempt record, guard, protections, one `batchUpdate`,
     read-back.
     - **Attempts (TO-P3 F2):** an attempt record gains `kind` (`sync` or `arrange`).
       - The Tidy confirm (and the automatic arrange) refuses while **any** attempt is unresolved.
       - The manual sync confirm refuses while an **arrange** attempt is unresolved ("an ordering write isn't
         confirmed yet"). It keeps today's warn-and-allow for unresolved sync attempts.
       - The last callback before sending re-checks this, excluding the attempt just recorded for this batch.
     - **Read-back:** a fresh parse; every edited cell holds its new value; PAYROLL is unchanged; and re-planning
       the arrange **with the approved rebinds in memory** gives no changes and no refusals (TO-S1 point 3).
       - Salaries are checked against the fresh `salary_exact`, not the rounded `row_values` (TO-P3 F4).
       - The re-plan uses a matching pass that **does not persist** (no `tab_reports` auto-binding).
     - **Persisting the rebinds (TO-P3 F4):** a compare-and-set.
       - For each rebind, the destination key must be unbound, or bound to the same player, **as of now**, and the
         source binding must be unchanged.
       - If another binding came in meanwhile (an Admin confirm during the write), nothing is overwritten: the
         result is "written, ordering unverified", and the owner's confirm stands.
       - Rebinds are persisted only after the read-back passes, and only while consent's identities still hold.
       - A source binding that became `confirmed` for the same player meanwhile is no conflict: the rebind carries
         `confirmed` (TO-P4 note).
       - **The set is conditional at the storage level (TO-P4 F1).** A get-check-put in the arranger alone isn't
         enough: `tab_reports` (`league_sheet.py:346, 362`) writes the whole row-bindings document from a snapshot
         taken earlier, and a page that finishes after the arrange would erase its rebinds. So every writer of the
         row-bindings and tab-bindings documents goes through one conditional update (TO-3a): read the document
         with its version, apply only that writer's own key changes to the current entries, write on the
         condition that the version is unchanged, and on a conflict re-read and re-apply (a few tries, then an
         error). `binding_rev` is incremented inside that update, so it's safe against competing writers too.
     - **Lost answer:** check the fresh cell values directly, with no matching and no binding writes (TO-S1
       point 3). `_landed` gets a value-only variant for both kinds.
       - **All new cells present:** go on to the read-back above, then the compare-and-set.
       - **Old, mixed or unknown:** no rebind is persisted. The tests cover each case.
7. **Automatic path** (TO-S1 point 4):
   - **With consent (TO-P3 F6):** every automatic check that the stored sheet would otherwise end goes on to a
     fresh read. There's no cached arranged shortcut: the stored rows lack `salary_exact`, and a player's Yahoo
     team or position can change while the order stays put.
     - On the fresh read, sync refusals are checked before the no-change branch: a refusal is logged, as today, and
       no arrange is tried.
     - The cost, while the switch is on: a check with no sync work takes two Google reads (the stored path's
       fresh read, then the arrange's own read with `G0` just before it), three with a write's read-back (TO-5,
       team-lead 2026-12-10: never pairing `G0` with an earlier read is worth the extra read).
   - **One batch per check.**
     - Sync goes first, unchanged. If it writes or refuses, that's the check.
     - Only when sync has nothing to write does it plan the arrange, from the fresh read. It writes if the plan is
       clean, and logs a skip with the reason otherwise (e.g. "row 12 needs a match").
   - **The trade-off:** after a roster change the order comes back at the next check with no sync work. Frequent
     roster changes can delay it. Recorded in DECISIONS.
   - Any unresolved attempt, of either kind, blocks both, as today.
   - With the switch off, nothing changes, fast path included.
   - Banner: "Ordered your tab: N rows moved (C cells)", "Tidied your tab (C cells)" when no row moved, or the
     reason; Admin's log: "ordering write", with "N rows moved" or "Tidied your tab" and the cells (TO-5, TO-F6).
8. **Unchanged:** roster sync's plan and digest, the cached no-change path, and SPEC §4a's other rules. **Changed
   for sync (TO-R1, TO-S2):** its write takes part in the write generation (§0.9), so it gains two refusals, "another
   write is in progress" and "the tab changed since it was read"; its lost-answer check reads values only (TO-3b);
   and the rows it binds after writing carry the binding they were planned under (§0.9). TO-6's DECISIONS entry
   records the new refusals.
9. **Concurrency (v3.4, after TO-R1 F1-F6 and TO-S2).** The Repository has no multi-document condition, so each
   rule below is decided inside one document's conditional update.
   - **The write generation and its owner (F1, F4; TO-S2 point 1).** One document for the league sheet:
     `{gen, owner, deadline}`. Every journaled write, sync or arrange, manual or automatic, through **one helper**
     so the paths can't diverge:
     - reads `G0` **immediately before the fresh sheet read whose plan it sends** (a confirm's re-read, never the
       preview's);
     - **claims** when recording its attempt, by one conditional update: a live owner (deadline not passed) refuses,
       "another write is in progress"; an expired owner (a request killed before its `finally`) is taken over: the
       update clears the owner and bumps `gen`, and this request refuses, "an earlier write was interrupted: try
       again", so the next request plans from a fresh read; otherwise `gen` must still be `G0` ("the tab changed
       since it was read" if not), and the update sets `gen = G0+1`, `owner` = this attempt, `deadline` = now +
       `ATTEMPT_SECONDS`. Every refusal here sends nothing;
     - in the last check before sending (after the caller's checks and the attempt blocker), requires `gen = G0+1`,
       `owner` = this attempt and the deadline not passed;
     - **releases** after sending, whatever the result (in the `finally`): a conditional update that, only while
       `owner` is still this attempt, bumps `gen` and clears `owner`. A failed release leaves the claim, which blocks
       both kinds (manual sync included) until its deadline; the write's known result is kept and the result flags
       the pending release, as `attempt_cleanup_failed` does today.
     So a plan is sent only if no other write was in flight or finished between its read and its send. A live
     claim or a failed release blocks every write. The attempt records keep their meaning: a released sync attempt
     whose outcome is unknown still only warns a manual sync (warn-and-allow), as today. The automatic sync's last
     check blocks on any unresolved attempt of either kind, legacy records included, excluding only its own (F4).
     Paths that send nothing (the cached no-change path, `up_to_date`, a refusal before recording) never claim or
     bump.
   - **One bindings document (F5, F2's window; TO-S2 points 2 and 4).** The row bindings move into the tab-bindings
     document: `{entries: {tab: team}, binding_rev, tab_rev: {tab: rev}, rows: {tab: {key: entry}},
     arrange_consent}`. `bind_tab` bumps `binding_rev`, sets the tab's `tab_rev` to it and drops the tab's `rows` in
     the **same** update (an unchanged binding is still a no-op that keeps its rows). So there is no cleanup lag, no
     per-row `_rev` and no tombstone.
     - **Every row writer carries the binding it was validated under:** the tab's `(team, tab_rev)` read in the same
       snapshot as the rows it matched. Its conditional update writes nothing unless the tab is still bound to that
       team at that `tab_rev`, and the caller reports "the tab's binding changed". That covers `tab_reports`' saves,
       `confirm_row` (the Admin POST passes the `(team, tab_rev)` of the report it validated, never a fresh one),
       `bind_written_rows` (the sync's planning binding, so the lost-answer path on an unbound or rebound tab writes
       nothing), `move_row_bindings` and consent.
     - **Consent's identity uses the tab's `tab_rev`** instead of the document-wide `binding_rev`.
     - **Migration:** while the document has no `rows` field, readers use the old `row_bindings` document's entries
       and `tab_rev` reads as 0; the first row writer copies them into `rows` inside its update (the legacy entries
       are read just before it). The old document is never deleted or written again. A request from an instance
       deployed before this change could still write the old document once; that write is lost (accepted: the
       owner's next confirm or report re-saves it).
     - Size: ~12 tabs × ~40 rows × ~100 bytes is well inside Firestore's 1 MiB document limit.
   - **One binding snapshot per arrange (F2; TO-S2 point 2).** `prepare_arrange` reads the bindings document once and
     uses that snapshot for the sync verdict's matching (a non-persisting pass), the planner and the rebinds'
     expectations. Persisting the rebinds always runs, even with no rebinds, and inside that one conditional update
     also checks **every final key** of a matched player: its current entry must be the snapshot's (absent counts),
     the rebind's, or the **planned player** `confirmed`; the source checks stay. Anything else is "ordering
     unverified" (§5's TO-3c note is corrected: a confirm at a final key needing no rebind is caught here). **The
     zero-edit "Keep in order" saves consent in that same update**, so no confirm can land between the check and
     the save. A confirm during the Sheets write can still turn a write into "ordering unverified"; consent is never
     saved on that code (TO-3c note).
   - **Automatic saves bind a player once per tab (F3; TO-S2 point 3).** A constraint on `tab_reports`' saves only;
     explicit confirms may still leave a player at two keys. On each try of its conditional update, a per-tab index
     of the current `rows` is built, and no key is saved for a player already bound at another key of that tab. A
     page matching an old stored sheet can't restore a key the arranger moved. **When a save is suppressed and the
     row's key holds a different player, that entry is deleted in the same update:** it no longer names the row's
     player, so it must not later prove a drop (`sheet_auto.py` `_unidentified_drops` reads a stored player off the
     roster as proof). A row whose stored player left the roster and that matches nobody keeps its entry, so the
     left-the-roster rule is unchanged. Cost: a stale key holding a player stops his new key being saved
     automatically (he is still matched on every page) until a confirm or a rebind replaces it.
   - **Withdrawing consent (TO-R4 findings 1, 2; TO-F5).** Withdrawal removes consent and bumps `consent_rev` in one
     update of the bindings document; a manual consent save adds consent only while `consent_rev` is still the
     plan's. Then, if consent was stored, it bumps the write generation, so a claimed automatic arrange fails its
     last check. **TO-R5 (TO-F7):** the manual save's revision is the **preview's** (signed in the confirm token), not
     the confirm's fresh snapshot's, so a withdrawal at any point after the preview leaves consent off. The automatic
     arrange's last check reads the authoritative consent, its identities and `consent_rev` (equal to the plan's),
     **after** the attempt blocker and the generation read, and samples the deadline after that read; withdrawal
     then stops the send without relying on the generation bump (a failed bump, or an overlapping "off" that
     returns before the first one's bump). **Accepted residual window (team-lead, 2026-12-10; TO-R5 accepted):**
     by event order, a withdrawal committing after the last check's consent read can't be seen; that one
     already-authorized batch can land after "off" succeeded. The time between that read and Google receiving the
     batch isn't bounded by the code. The batch is a permutation (PAYROLL unchanged) and reversible, and closing the
     window would make withdrawal wait on or be refused by a write in flight, while turning consent off must always
     work. TO-6 records it in SPEC §4a by event order.
   - **Local JSON is single-writer (F6).** It is the dev store and refuses to run on Vercel; the Repository contract
     and SPEC §3 say its conditional put is atomic only within one serialized writer for the whole file. Firestore
     enforces the condition on the server.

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
     - `C,LW`, an unknown position, and salary ties;
     - an IR block with players and an empty IR row: each IR player keeps his row, and no counted player lands in
       an IR row.
   - Hypothesis properties:
     - each player's four cells end up in exactly one slot;
     - pinned lines and non-slot rows are never edited;
     - every IR row keeps its player (only its text is tidied);
     - PAYROLL is unchanged;
     - arranging twice gives no edits;
     - `guard` passes.
   - mutmut on the new module and any `domain` module touched (`rm -rf mutants` first). Treat every status other
     than `killed` as a survivor and hand-check it.
3. **TO-3a: conditional binding writes (TO-P4 F1).** Independent of arranging; it also closes today's lost-update
   race between `tab_reports` and an Admin confirm.
   - The Repository gains a versioned read and a conditional put that raises a conflict error when the document
     changed (or appeared) since the read. Firestore: the `:commit` write's `currentDocument` precondition
     (`updateTime`, or `exists: false`), with the version from `batchGet`'s `updateTime`. In memory and local
     JSON: a per-document counter.
   - One service helper, "update a document by a function, retrying on conflict".
   - Every writer of `ROW_BINDINGS` and `TAB_BINDINGS` moves onto it, each applying only its own key changes to
     the current entries: `bind_tab` (both documents), `tab_reports` (it matches on its snapshot and writes a key
     only where the current entry still equals the snapshot's, so a key changed meanwhile is left for the next
     page load; this keeps today's rebinding of a player who left the roster), `confirm_row`, `bind_written_rows`.
   - Tests:
     - the storage contract for the conditional put, also against the Firestore emulator;
     - the TO-P4 interleaving, deterministic: a page reads old bindings, a competing writer commits, then the page
       saves an unrelated match; the competing entry survives;
     - a conflict re-applies on the fresh entries; repeated conflicts end in an error, with nothing written.
   - Update the storage module's "one writer at a time" docstring, and add a dated DECISIONS entry.
4. **TO-3b and TO-3c: the write plumbing, with arranging disabled (TO-P3 F7).** Split in two by team-lead
   (2026-12-10) to fit one session each. There's no route or consent yet, and `ARRANGE_ENABLED` stays False.
   - **TO-3b:** `ARRANGE_ENABLED`; `prepare_arrange` (§0.3); the attempt `kind` and the cross-kind refusals (§0.6);
     the value-only `_landed` variant. Tests:
     - `prepare_arrange` passes exactly the sync result's rows, roster and `salary_exact` to the planner;
     - a matched player with no Yahoo name refuses;
     - a manual sync is refused while an arrange attempt is unresolved, and still warned for a sync attempt; an old
       record without `kind` reads as sync;
     - the value-only `_landed`: all new, old, mixed and unknown cells, with no binding written.
   - **TO-3c:** the non-persisting matching pass for read-backs; the read-back with in-memory rebinds and exact
     salaries; the rebinds compare-and-set, on TO-3a's conditional update; the lost-answer flow. Tests:
     - a lost reply: all new, old, mixed or unknown cells (rebinds persisted only for all new);
     - a conflicting Admin confirm during the write is preserved, giving "ordering unverified";
     - exact-salary verification.
5. **TO-4a and TO-4b: the manual Tidy page and consent.** Split in two by team-lead (2026-12-10) to fit one session
   each: the services first, then the web.
   - **TO-4a, services:** the arrange digest with `kind`, rebinds and the identities (spreadsheet hash, `sheet_id`,
     tab title, team, `binding_rev`); `binding_rev` in `bind_tab`, inside its conditional update; consent storage and
     validity (§0.5) and its withdrawal; the confirm service (digest check, the TO-3 pipeline, consent saved after
     the verified write); the zero-edit "Keep in order" (re-read, re-plan to the same digest, consent saved, no
     Google write). Every service entry point checks `ARRANGE_ENABLED` (tests patch it True). Tests:
     - a permute-only confirm writes;
     - a change between preview and confirm is refused;
     - a recreated tab, another spreadsheet, or an unbind and rebind voids consent, including an old zero-edit
       confirm;
     - with `ARRANGE_ENABLED` False, every entry point refuses.
   - **TO-4b, web:** the `/admin/sheet/tidy` routes, template, preview (a forced Yahoo fetch, no automatic check
     dispatched) and confirm; the Admin switch (off) and link; the Update preview's "an ordering write isn't
     confirmed yet" with its confirm disabled (§5, TO-3b). Tests: the page flows through the services, the switch
     only withdraws, every route refuses while `ARRANGE_ENABLED` is False, and no cell outside the parsed ranges is
     rendered.
5b. **The TO-R1 fix round (§0.9),** after TO-4a and before TO-4b; one commit each, split by code area. Split in
   four by team-lead after TO-S2 (2026-12-10) to fit one session each.
   - **TO-F1, the write generation** (`sheet_update.py`, `sheet_auto.py`, the generation document): the helper,
     `G0` before each fresh read, claim, last check, release, expiry takeover; the automatic sync's last check on
     either kind (F4). Tests: each F1 interleaving in both directions (a sync completing inside an arrange's window,
     and the inverse); a writer starting and finishing inside the window; **a writer already in flight when another
     reads `G0`** (TO-S2 point 1); a failed release blocks both kinds, manual sync included, and keeps the known
     result; an expired claim is taken over and that request refuses; a late manual sync against the automatic one
     and the inverse; the no-change and `up_to_date` paths don't touch the generation.
   - **TO-F2a, one bindings document** (`league_sheet.py`, `sheet_tidy.py`, `demo.py`, `routes/admin.py`): `rows` and
     `tab_rev` in the tab-bindings document, `bind_tab` in one update, every row writer carrying `(team, tab_rev)`,
     consent on `tab_rev`, the migration, the F6 contract text in the Repository docstring and SPEC §3. Tests: the
     migration (legacy `row_bindings` read, copied on first write, never deleted); a confirm after a rebind survives;
     an Admin confirm validated before an unbind and rebind to the **same** team writes nothing; the sync lost-answer
     path on an unbound tab writes nothing; legacy documents without `tab_rev`.
   - **TO-F2b, arrange bindings** (`sheet_arrange.py`, `sheet_tidy.py`, `league_sheet.py`): one snapshot, every
     final key checked, zero-edit consent in the same update (F2); once per tab with the displaced-entry delete (F3);
     TO-4a's untested storage-error branches. Tests: both F2 probes; zero rebinds with a confirm at an unchanged final
     key; the F3 order (sheet read first, bindings read last); the suppressed-save-then-unmatched drop is refused; the
     left-the-roster test unchanged.
   - **TO-F3, small fixes:** exact salaries in the arrange lost-answer check (F7); the generated property checks
     position and team too (F8).
   - **TO-F4** (after TO-R2): its two Medium findings, the last check's clock and the legacy read only when
     unmigrated. Then **TO-R3**, a narrow re-check of TO-F4.
   - **TO-F5 and TO-F6** (after TO-R4, before TO-6): consent withdrawal races (findings 1, 2, 4), then the upload
     cache, Admin's read, route tests and TO-5's notes (3, 5, 6). Then **TO-R5**, a narrow re-check.
   - **TO-F7** (after TO-R5, before TO-6): the two withdrawal findings (the preview's signed `consent_rev`; the
     automatic last check's consent read last). Then **TO-R6**, a narrow re-check of TO-F7.
   - **TO-R2** (narrow re-check of TO-F1 to TO-F3) names in its scope: the migration, crash takeover, a failed
     release, and the same-team rebind.
6. **TO-5: the automatic path.** §0.7: a fresh read with consent, one batch per check, the re-checks (consent,
   attempts, the flag), the log and banner.
   - Tests:
     - the switch off is unchanged;
     - with it on: sync first, then arrange at the next check;
     - a refusal is logged;
     - consent withdrawn mid-check;
     - an unresolved attempt blocks;
     - a sorted stored tab whose player changed NHL team still re-reads and tidies.
7. **TO-6: docs and enabling.**
   - SPEC §4a: "Arranging my tab" and the automatic path.
   - DECISIONS: a new dated entry with §0, §1 and the trade-off.
   - The plan's notes.
   - `ARRANGE_ENABLED = True`: the owner answered §3 with no (2026-12-10). Enable it only after TO-5's
     implementation review approves.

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

None open.

- **Answered (the owner, 2026-12-10):** does any formula anywhere in the league sheet (another tab, the summary)
  depend on which row a player is in on your tab? That covers a single player's cell, a total over some specific
  rows, or a lookup into your rows. Your PAYROLL total over the whole range is fine. Asked 2026-12-10, widened
  after TO-P3 F1. **The answer:** "in my league sheet there is only total salary calculation that would point at a
  player's cells." So no: the prerequisite in §0.1 is met.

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

### TO-P3 (v3, quality-mgr, 2026-12-10, at `d9fdd03`): not ready, 7 findings (5 High, 2 Medium)

team-lead checked each against the code (`writer.py:105, 163`, `routes/sheet_update.py:107-110, 162-171`,
`services/sheet_update.py:258`, `league_sheet.py:371, 383`, `domain/sheet_update.py:142, 150-155, 175`,
`sheet_auto.py:324-325`). All are accepted:

| # | Severity | Finding | Resolution (v3.1) |
|---|---|---|---|
| F1 | High | Ask about fixed subsets and lookups too; enforce the answer on the server-side entry points. | §0.1: the widened question, and `ARRANGE_ENABLED` checked at every entry point; TO-6 enables it. |
| F2 | High | Unresolved attempts aren't enforced across kinds; manual sync sends with no guard. | §0.6: an attempt `kind`; Tidy refuses on any unresolved attempt, and manual sync refuses on an unresolved arrange one. |
| F3 | High | Consent must cover the spreadsheet and the binding generation. | §0.5: the spreadsheet hash and `binding_rev`, in consent and in the digest. |
| F4 | High | Persisting rebinds can overwrite a concurrent confirm; lost-answer outcomes; exact salaries in verification. | §0.6: compare-and-set, "ordering unverified" on a conflict, rebinds only when all new cells are present, `salary_exact` in the read-back. |
| F5 | High | An empty Yahoo name could make a player row nameless. | §0.3: a usable name is required for every matched player. |
| F6 | Medium | A sorted stored tab can't prove it's tidy. | §0.7: with consent, always a fresh read; refusals are checked before no-change. |
| F7 | Medium | Who owns the sync precondition; split TO-3. | §0.3: `prepare_arrange`. §2: the plumbing (TO-3) is split from the route and consent (TO-4). |

### TO-P4 (v3.1 narrow re-check, quality-mgr, 2026-12-10, at `10ec590`): ready with changes, 1 High

TO-P3 F1-F3 and F5-F7 closed; F4's original cases addressed. team-lead checked the new finding against the code
(`league_sheet.py:346, 362, 175-178, 371-372, 383-384`; `storage/repository.py:59`, whose `put` replaces the whole
document; `storage/firestore.py:86`) and accepts it:

| # | Severity | Finding | Resolution (v3.2) |
|---|---|---|---|
| F1 | High | An older whole-document binding write (`tab_reports`) can erase a successful arrange compare-and-set; `binding_rev` needs the same protection. | §0.6 and new phase TO-3a: a storage-level conditional update that every binding writer uses, applying only its own changes; the interleaving test. |
| Note | - | Reuse the manual preview's `suppress_sheet_auto`; use the auto path's fresh roster. | §5. |
| Note | - | Old attempt records lack `kind`; keep a newer `confirmed` method on rebind. | §5 and §0.6. |

The plan is approved. TO-2 and TO-3a can go in either order; TO-3b needs both.

### TO-R1 (implementation review of TO-1..TO-3c, quality-mgr, 2026-12-10, at `40528a9`): changes needed, 8 findings (2 High, 4 Medium, 2 Low)

team-lead checked each against the code (`sheet_arrange.py:88-90, 149, 234, 262-280`; `sheet_update.py:302, 325-326,
415-432, 480-505`; `sheet_auto.py:354-372`; `league_sheet.py:171-191, 364-380, 460-490`; `local_json.py:13, 76-80`;
`storage/factory.py:54-58`). All are accepted. F4 and F5's lost-answer half are on today's live sync path, so they
block merging PR #36, not only enabling.

| # | Severity | Finding | Resolution (v3.3) |
|---|---|---|---|
| F1 | High | A stale arrange can undo a completed sync (a successful write deletes its attempt record), and the inverse. | §0.9 the write generation, every journaled write; TO-F1. |
| F2 | High | Planning and rebinds use different binding reads; the read-back can't see a confirm at an unchanged final key. | §0.9 one snapshot per arrange, and every final key checked in the rebinds' conditional update; TO-F2b. §5's TO-3c note corrected. |
| F3 | Medium | A page holding an old stored sheet can restore a moved key. | §0.9 automatic saves bind a player once per tab; TO-F2b. |
| F4 | Medium | The automatic sync's last check misses a new unresolved sync. | §0.9 the generation, and the automatic last check blocks on either kind; TO-F1. |
| F5 | Medium | `bind_tab`'s two writes can erase a newer confirm; the sync lost-answer path can bind rows on an unbound tab. | §0.9 one bindings document (v3.4, after TO-S2 point 4; v3.3 had a per-row `_rev`); TO-F2a. |
| F6 | Medium | Local JSON's conditional put is check-then-write. | §0.9 scoped: local JSON is the dev store (refused on Vercel, `factory.py:54-58`), single-writer by contract; TO-F2a. |
| F7 | Low | The arrange lost-answer check uses rounded salaries. | Exact salaries for arrange; sync unchanged; TO-F3. |
| F8 | Low | The generated property checks only name and salary. | Position and team too; TO-F3. |

### TO-S2 (strategy check of v3.3 §0.9, quality-mgr, 2026-12-10, at `40528a9`): sound with changes, 5 points

team-lead checked each against the code (`sheet_update.py:289-305, 459-509`; `sheet_auto.py:166-185`;
`league_sheet.py:40-42, 172-201, 364-392, 434-458, 556-575`; `documents.py:24-40`; `routes/admin.py:460-476`;
`sheet_tidy.py:46, 157-185`). All accepted; v3.4.

| # | Severity | Point | Resolution (v3.4) |
|---|---|---|---|
| 1 | High | The generation has no owner: a manual sync that reads `G0` after another write's claim passes both checks while that write is in flight, or after its end bump fails (the blocker only warns a manual sync about a sync attempt). | §0.9 the generation's owner: claim, release, expiry takeover; a live claim or failed release blocks both kinds; warn-and-allow kept for a released unknown sync; one helper; G0 before the confirm's re-read; no-change paths untouched. TO-F1. |
| 2 | Medium | Zero-edit consent is saved after the final-key check, in another update; same-player exception must name the planned player. | §0.9 the zero-edit consent save is in the final-key check's update (one document now); "the planned player". TO-F2b. |
| 3 | Medium | A suppressed automatic save leaves a departed player's entry at the row's key, which can later prove a false drop. | §0.9 the displaced entry is deleted in the same update; the rule is worded as a constraint on automatic saves. TO-F2b. |
| 4 | High | The `_rev` rule left a cleanup lag between two documents; writers must carry the revision they were validated under (Admin POST, a landed sync). | §0.9 one bindings document (the reviewer's first option): `bind_tab` drops rows in the same update; every row writer carries `(team, tab_rev)`; migration from the old document. TO-F2a. |
| 5 | — | F6 needs one serialized writer for the whole file, in the contract and SPEC §3; coordinate both `write_update` paths; keep the no-change path, digest and wording. | §0.8 and §0.9 text. TO-F1, TO-F2a. |

### TO-R2 (narrow re-check of TO-F1 to TO-F3, quality-mgr, 2026-12-10, at `0011c1a`): changes needed, 2 new Medium

Every TO-R1 finding (F1-F8) and TO-S2 points 2-5 closed; point 1 open on the final expiry (new finding 1). The
reviewer accepts the TO-F2b fail-safe (`ordering_unverified` for a same-player autosave at an absent final key).
team-lead checked both new findings against the code (`sheet_update.py:585-595`, `league_sheet.py:718-735`); both
accepted.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Medium | The last check samples `now` before awaiting the blocker and the generation read, so a claim expiring during those reads still sends. | Sample the clock after the generation document is read, immediately before deciding; a test with an otherwise valid claim and no takeover, expiry landing during the read. TO-F4. |
| 2 | Medium | `_update_bindings` reads the legacy document before every write, so after migration a failed legacy read blocks a healthy write (an Admin confirm, a sync's settlement after Google wrote). The §5 TO-F2a note called the read harmless: wrong. | Read the legacy document only when the conditional update meets a snapshot without `rows`; a retry that sees `rows` ignores it. A test: migrated document, legacy read failing, the write succeeds. TO-F4. |

### TO-R3 (narrow re-check of TO-F4, quality-mgr, 2026-12-10, at `fea3f32`): approve

Both TO-R2 findings closed (the last check's clock after the generation read; the legacy read only for an unmigrated
snapshot), each pinned by a test the reviewer saw fail against the old code. No new High or Medium. Gates green
(3291 passed, 43 skipped). The TO-R1 fix round is complete; next TO-4b, then TO-5.

### TO-R4 (implementation review of TO-4a, TO-4b, TO-5, quality-mgr, 2026-12-10, at `c5b75e5`): changes needed, 3 Medium + 3 Low

team-lead checked each against the code (`sheet_tidy.py:210-218, 288-295, 328-365`; `sheet_update.py:585-600`;
`sheet_auto.py:376-385, 474-482, 513-520`; `routes/admin.py:240, 320-326`; `routes/sheet_tidy.py:141, 172-174`). All
accepted. Privacy: no issue found.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Medium | A Tidy confirm in flight restores consent after the owner withdraws it (the rebinds' `also` re-adds it; zero-edit too). | Withdrawal bumps a `consent_rev` in the bindings document; both manual saves capture it at plan time and save consent only while it is unchanged. The rebinds still settle for a verified batch; the result says consent stayed off. TO-F5. |
| 2 | Medium | The automatic arrange can send after a withdrawal that lands during the last check's journal reads (consent is checked first). | Withdrawal also bumps the write generation (after the bindings update), so a claimed write's `_still_claimed` fails; the TO-R3 deadline check is kept. Test the late interleaving with zero batches. TO-F5. |
| 3 | Medium | An uploaded fallback copy (no tab IDs) suppresses automatic arranging despite valid live consent. | When the cached copy can't establish tab identity, decide from the stored consent and the current binding whether a live read is needed; the tab ID is checked on the fresh read before a batch. Tests: upload cache with an unchanged tab ID, and with a recreated tab. TO-F6. |
| 4 | Low | Zero-edit "Keep in order" can save consent while an attempt that appeared during its fresh read is unresolved. | Re-check the blocker after the fresh plan, before the consent save. TO-F5. |
| 5 | Low | Admin's consent lookup repeats the bindings read; its failure takes Admin down (503) with arranging off. | Derive the switch state from the bindings snapshot Admin already reads. TO-F6. |
| 6 | Low | Route tests don't pin the POST's forced Yahoo fetch or that a refused Tidy leaves the roster eligible for the automatic sync. | Tests with a warm cache and a change first seen by the POST; after a refusal a normal page still dispatches the check. TO-F6. |

TO-5's open notes (reviewer's view, team-lead's call): the redundant attempt check in `_arrange`'s `before_write`
stays (harmless; removing it changes error precedence). The two weak tests are strengthened (consent-off seen through
the banner; the missing-team test asserts `problem_no_team` and zero live reads), and a tidy-only success reads
"Tidied your tab (N cells)": TO-F6. The two-read cost stands (§0.7); TO-6 documents it.

### TO-R5 (narrow re-check of TO-F5, TO-F6, quality-mgr, 2026-12-10, at `d4a86b5`): changes needed, 2 Medium

TO-R4 findings 3 to 6 closed, TO-5's notes handled. team-lead checked both against the code
(`sheet_arrange.py:103-111`: the sheet is read before the bindings snapshot whose `consent_rev` the confirm uses;
`sheet_tidy.py:105-117`: the digest has no revision; `sheet_tidy.py:280-288`: the bump runs only when consent was
stored in this call and its failure is logged; `sheet_update.py:606-616`: the caller's `before_post` runs before
the blocker and `_still_claimed`, whose clock sample is the last). Both accepted.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Medium | A confirm (or a reused zero-edit preview) re-enables consent when the withdrawal lands during its fresh sheet read: the revision comes from the snapshot read after it. | The confirm token signs the preview's `consent_rev` with the digest; `_Consent` uses that revision, so any withdrawal after the preview leaves consent off (`consent_withdrawn`; the rebinds still land). Tests: withdrawal during the fresh read, for Tidy and zero-edit Keep, and a reused preview token after an off. TO-F7. |
| 2 | Medium | A claimed automatic arrange can still send after a completed withdrawal when the generation bump fails, or when an overlapping "off" returns before the first one's bump. | The last check reads the authoritative consent (identities and `consent_rev` equal to the plan's) after the attempt blocker and the generation read, and samples the deadline after it. Tests: a failed bump and an overlapping off, each with a claimed writer, zero batches. TO-F7. |

Accepted by the reviewer: the cutoff after the final authorization read (SPEC §4a describes it by event order, not
as sub-second; §0.9 corrected) and the collateral `generation_changed` refusals.

### TO-R6 (narrow re-check of TO-F7, quality-mgr, 2026-12-10, at `430d6ce`): approve

Both TO-R5 findings closed; the reviewer's TO-R5 reproductions rerun and pass; zero new High or Medium. Manual sync
and Tidy keep their attempt and claim guards; the deadline is sampled after the final awaited check. The accepted
send cutoff is the final consent snapshot. Nothing to triage. Next: TO-6.

### TO-R7 (narrow re-check of TO-6, quality-mgr, 2026-12-10, at `544b92d`): changes needed, 2 Medium + 5 Low

All documentation except finding 7 (one test assertion). The flag and the write gates are correct. team-lead
checked findings 1 and 2 against the code (`sheet_tidy.py:360-399`: a Tidy confirm refused `tab_changed` returns
before any consent outcome; `sheet_tidy.py:186-193`: Admin's `consent_held` compares the stored record with the
current identities, so a hold clears when they return; `sheet_auto.py:459`: the sync write doesn't depend on
consent). All accepted.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Medium | SPEC says the next check after "off" sends nothing, and that an older Tidy confirm still writes. | Say: "off" stops automatic arranging; automatic updates continue under Auto-update my tab; an older Tidy confirm is refused ("the tab changed since it was read") if its read began before the withdrawal's generation bump landed, and otherwise writes and leaves consent off; the bump only follows a stored consent and can fail. SPEC and DECISIONS. TO-F8. |
| 2 | Medium | SPEC says "on hold" lasts until a new Tidy confirm; a hold clears on its own when the identities return. | Say: on hold while any identity differs; it holds again if they return; the tab's binding revision (unbind and rebind, even to the same team) ends it for good, needing a new confirm. TO-F8. |
| 3 | Low | "Checks every salary exactly" overstates the read-back. | Every edited cell, each written salary exactly, PAYROLL unchanged, a clean re-plan. TO-F8. |
| 4 | Low | "Every reason" and the sort and attempt rules are loose. | The preview lists the first group of refusals (the final-key ones only when that group is empty); the confirm reports the first. Both Tidy actions refuse any unresolved attempt, sync included ("an earlier write's outcome isn't known yet"). Sort: by the position Tidy writes (Yahoo's first position), then salary, then name. TO-F8. |
| 5 | Low | The two-read cost lacks its condition. | Two reads when arrange planning runs (a sync refusal ends on the first), normally three for a verified write. SPEC and DECISIONS. TO-F8. |
| 6 | Low | Plan §0.1 still says `ARRANGE_ENABLED = False`. | State True, and what False does. TO-F8. |
| 7 | Low | The writer-off route test posts only `action=tidy`. | Add a signed Keep POST: 404, no consent. TO-F8. |

### TO-R8 (narrow re-check of TO-F8, quality-mgr, 2026-12-10, at `e22285e`): changes needed, 1 Medium + 2 Low

TO-R7 findings 2, 3, 6, 7 closed; 1, 4, 5 partly. Documentation only. team-lead checked each against the code
(`sheet_update.py:342-350, 606-621`: the generation is compared at the claim and at the last check's
`_claim_deadline` read, not at the sheet read; `sheet_arrange.py:207` returns `up_to_date` before the journal;
`sheet_auto.py:420, 459` and `sheet_update.py:485, 507`: a first plan with sync edits goes on to `write_update`,
which reads again). All accepted; team-lead gives the exact text in TO-F9.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Medium | The bump's refusal is tied to "a read that began before the bump"; the boundary is the claim checks. | A write that read the generation before the bump and checks its claim after it refuses; one past its last claim check sends. An older preview never turns consent back on, whether or not its write goes ahead. SPEC and DECISIONS. TO-F9. |
| 2 | Low | "Both confirms refuse while an attempt is unresolved" overstates the no-edit confirm. | The batch and Keep's consent save are refused; a confirm finding the tab arranged sends nothing (up to date). TO-F9. |
| 3 | Low | "A check whose update refuses ends on its first read" is too broad. | Scoped to update refusals in the first fresh plan. SPEC and DECISIONS. TO-F9. |

### TO-R9 (narrow re-check of TO-F9, quality-mgr, 2026-12-10, at `cddb10f`): changes needed, 1 Low

TO-R8 findings 2 and 3 closed; finding 1 reduced to one Low. team-lead checked it (`sheet_update.py:614-621`: after
`_claim_deadline` the journal still runs `before_post`, then the deadline). Accepted.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Low | "One already past its last claim check goes ahead" ignores the checks after it (the automatic consent check, the deadline). | Say a bump after that check can't change the generation it already read, but the later checks still apply. SPEC, DECISIONS and the plan's TO-F9 note. TO-F10. |

## 5. Implementation notes

- **TO-4:** the Tidy preview sets `request.state.suppress_sheet_auto = True`, as the manual Update preview does
  (`routes/sheet_update.py:89`), so it doesn't dispatch a competing automatic check (TO-P4).
- **TO-5:** the automatic arrange uses the fresh Yahoo roster the check already read; no second roster fetch.
- **TO-1 (done, `d88a394`):** `SheetRow.salary_exact` is left out of equality (`compare=False`), so a fresh row
  still equals its stored round trip. TO-2 and TO-3b read the field directly; never rely on `==` between rows to
  compare exact salaries.
- **TO-2 (done, `f924400`):** `plan_arrange(rows, layout, roster, bindings, *, sync, salary_exact)` in
  `domain/sheet_arrange.py`. `sync` is the full `plan_update` result on the same read; `salary_exact` maps a row
  number to its exact amount (a missing row refuses as not whole dollars); `bindings` maps a row key to
  `(player_id, how)`. team-lead accepted, 2026-12-10:
  - **Refusal order:** the first group is reported together (needs a match, update your tab first, columns,
    formula, salary, missing Yahoo name). The final-key refusals (a collision, a key stored for another player) come
    only when that group is empty, since keys mean nothing until names and matches are sound.
  - A matched row whose player is off the roster, or two rows on one player, reads "Row N needs a match".
  - A named IR-labelled row outside the IR block is filtered as `plan_update` does; sync refuses it, so "Update
    your tab first".
  - `Rebind.how` is the source key's stored `how`, or None when that key has no stored binding for this player.
- **TO-3b (team-lead, 2026-12-10):** `prepare_arrange(repo, clock, source, snapshot)` reads the sheet fresh but
  takes the Yahoo snapshot from its caller, as `write_update` does. The caller must pass a fresh roster: TO-4's
  routes fetch with `page_data(force=True)`; TO-5 passes the check's own fresh read.
- **TO-3b (done, `4576c3c`), accepted by team-lead:**
  - The attempt-kind check runs for every journaled write, automatic ones included. A manual sync whose attempt
    listing fails is now refused (`storage_failed`); it fails safe.
  - **For TO-4:** the Update preview still shows the generic "earlier write" warning and a live confirm when an
    arrange attempt is unresolved; the confirm then refuses. TO-4 makes the preview say "an ordering write isn't
    confirmed yet" and disable the confirm.
  - The sync lost-answer check no longer persists automatic matches (it reads values only). The sync read-back
    after it still does, as today; TO-3c's non-persisting pass is for the arrange read-back only (§0.8).
- **TO-3c (done, `40528a9`), accepted by team-lead:**
  - "Ordering unverified" is `kind="written"`, `code="ordering_unverified"`: the cells are verified, so the attempt
    is cleared, but the rebinds weren't saved. **TO-4a saves consent only on a full success, never on this code;
    TO-5 logs "Ordered your tab" only on a full success.** Key on the code, not on `ok`.
  - A read-back or storage failure after the write (a conflict after the retries included) is "unknown", as for
    sync: the attempt stays open.
  - The rebinds are all or none. A stale source entry for another player is left in place.
  - The read-back re-plans from the plan-time bindings plus the rebinds, not current storage. PAYROLL must equal the
    pre-write value exactly. **Corrected by TO-R1 F2:** the compare-and-set as built checks only the rebinds' keys;
    §0.9 extends it to every final key.
  - **For TO-4a:** `write_arrange` checks neither `ARRANGE_ENABLED` nor the digest; TO-4a's confirm service does,
    in `before_write`. TO-4a also adds the consent re-check between the read-back and persisting the rebinds (§0.6:
    "only while consent's identities still hold").
- **TO-4a (done, `6cb9b3b`), accepted by team-lead:** `services/sheet_tidy.py` (`preview_tidy`, `confirm_tidy`,
  `keep_in_order`, `consent_holds`, `withdraw_consent`).
  - Consent is one record, `arrange_consent` in the tab-bindings document, saved by one conditional update that
    re-checks the binding. Its `binding_rev` is the document-wide counter for now; TO-F2a switches it to the tab's
    `tab_rev` (§0.9).
  - The digest also covers the changes, refusals, payroll and problem, so a refused plan can't hash like a clean one.
  - Result codes (key on the code, never on `ok`): `binding_changed` (written, cells verified, no consent),
    `arrange_off`, `problem_identity` (preview), `tab_changed` (digest mismatch). **Since TO-F2b** consent is saved in
    the rebinds' update, so `consent_unsaved` is gone: a binding change there is `ordering_unverified`.
  - A confirm whose re-read is already arranged returns `up_to_date` and saves no consent: TO-4b offers "Keep in
    order" there. `withdraw_consent` and `consent_holds` work with the flag off; the rest refuse.
  - The services take `spreadsheet_id` (TO-4b passes `LEAGUE_SHEET_ID`); only its hash is stored.
  - Untested branches (TO-F2b adds tests): the storage-error branches of the consent save and `keep_in_order`, and
    `keep_in_order`'s consent update losing a race.
- **TO-F1 (done, `8c13f45`), accepted by team-lead:**
  - The generation is `write_generation` in the `league_sheet` collection; `journaled_write` takes `gen0=` (required).
    `write_update` reads `G0` before its re-read; `prepare_arrange` reads it before `read_league_sheet` and carries it
    on `ArrangeUpdate.gen` (not in the Tidy digest).
  - Codes, in `BLOCKED`: `write_in_progress`, `write_interrupted`, `generation_changed` (the last check answers
    `generation_changed` for every failure, this write's own deadline included).
  - F4 lives in `attempt_blocker`: `source="auto"` waits for any unresolved attempt, either kind, legacy included,
    at the first and last checks alike (only `journaled_write` knows its own attempt ID).
  - The attempt blocker runs before the claim, so the existing wording still answers the cases it already refused;
    `write_in_progress` shows for a manual sync against a sync in flight (TO-S2 point 1) and after a failed release.
  - `WriteResult.release_failed` is separate from `attempt_cleanup_failed`; the message appends `RELEASE_FAILED`;
    the automatic banner and Admin log show it. The release runs whenever the claim was tried and not refused, a
    claim that raised included (owner-conditional, so harmless if the claim never landed).
  - For TO-R2: `_still_claimed`'s deadline clause isn't tested on its own; the asyncio in-flight test doesn't pin
    its order (the `("sync", "sync", "write_in_progress")` case does).
- **TO-F2a (done, `0dd553b`), accepted by team-lead:**
  - `league_sheet.py`: `Bindings` (one read), `TabBinding(team_key, tab_rev)`, `load_bindings`, `tab_rev(doc, tab)`,
    `holds(doc, tab, binding)`, `_update_bindings` (the one write helper; it carries the migration; it read the
    legacy document before every update, which TO-R2 finding 2 showed is a live dependency: TO-F4). `TabReport.tab_rev` and `.binding`.
  - Row writers: `tab_reports` (per tab, the snapshot's binding); `confirm_row(..., binding)` raises "the tab's
    binding changed: check it again"; `bind_written_rows(..., binding) -> bool` returns False with a log line and no
    flag on the `WriteResult` (Google already has the change; the next page re-matches the rows by name);
    `move_row_bindings(..., binding)`: a changed binding conflicts on every rebind key (`ordering_unverified`).
  - `SheetUpdate.binding` is the report's binding (not in the digest). Arrange passes `update.sync.binding` (from
    `tab_reports`' snapshot); TO-F2b's one snapshot replaces both reads. The Admin POST uses the binding of the
    report it validated in the same request (`page_data` per POST); the form carries no `tab_rev`.
  - Consent's `Identity.tab_rev` is the tab's; a stored consent record without `tab_rev` never holds.
  - DECISIONS: "2026-12-10 — One bindings document". F6 text in the Repository and local JSON docstrings and SPEC §3.
  - Known limit: an instance deployed before this change could write `row_bindings` once (lost) or bind a tab
    without setting `tab_rev`; both clear on the next bind or confirm.
- **TO-F2b (done, `f86054e`), accepted by team-lead:**
  - `prepare_arrange` reads the bindings document once, after the sheet, and matches with `match_reports`, saving
    nothing. `ArrangeUpdate.finals` maps each matched player's final key to the planned player (derived in the
    service; `domain/` untouched). `Bindings.entries(tab)` replaces `load_row_binding_entries` (removed).
  - `move_row_bindings(..., finals=, also=)` always runs its update; with no rebinds and no `also` it checks and
    writes nothing. A changed binding conflicts on every rebind and final key (or the tab's name when there are none).
  - Consent is saved by `also` in that same update, for the zero-edit "Keep in order" **and** for "Tidy and keep in
    order", so it lands only on a full success. Consent's identity comes from the snapshot's binding
    (`update.sync.binding`). `confirm_tidy`'s `before_write` keeps one fresh `holds` read as a pre-write guard.
  - F3 as §0.9: the displaced-entry delete is gated like the save (`holds` plus an unchanged entry).
  - SPEC §6 gets one sentence on the once-per-tab rule; DECISIONS "2026-12-10 — Arrange bindings: one snapshot,
    every final key, once per tab (TO-F2b)".
  - Fails safe, accepted: a page auto-saving the planned player at a final key the snapshot had absent, during the
    write, makes the arrange "ordering unverified" (only the three §0.9 cases pass). Rare, and the cells are already
    right; TO-R2 may say whether to allow the planned player under any `how`.
  - The live-path test `test_a_page_never_overwrites_an_entry_changed_since_its_read` now asserts the suppressed key
    is absent (the once-per-tab rule).
- **TO-F3 (done, `82c9ec3`), accepted by team-lead:** `_landed(..., *, exact=False)` and `_write_and_verify(...,
  exact=False)`; only the arrange's `send` sets `exact=True`, so a salary off by cents is `unknown`/`lost_answer`/
  `applied="maybe"` for an arrange and unchanged for a roster sync. `_arranged_wrong` keeps its own exact check and
  wording. The property asserts each named row's position and team cells (F8).
- **TO-F4 (done, `e650c80`), accepted by team-lead:** `_still_claimed(repo, gen0, owner, clock)` reads the clock
  after the generation document arrives (the attempt blocker keeps its own sample). `_update_bindings` starts with no
  legacy rows; `apply` raises a private `_UnmigratedError` on a document without `rows`, and the helper then reads the
  legacy rows and runs `update_document` once more (its own retry budget, so at worst 2 × `TRIES`). A retry that sees
  `rows` uses them. A migrated document never reads the legacy one.
- **TO-4b (done, `1fa2927`), accepted by team-lead:** `web/routes/sheet_tidy.py` and `sheet_tidy.html`.
  - GET `/admin/sheet/tidy` suppresses the automatic check and forces a Yahoo fetch (every GET, the redirect after a
    confirm included); its digest has its own salt (`fha-sheet-tidy-v1`, 600 s). POST `action=tidy|keep`. The page
    keys on the code: success only when the code is None, no `release_failed`, and the kind is written or
    `up_to_date`; every other code flashes the service's own message. `up_to_date` offers "Keep in order".
  - POST `/admin/sheet/tidy/consent` only turns consent off, and works with `ARRANGE_ENABLED` False (team-lead's
    answer to the developer, 2026-12-10: withdrawing is the safe direction). With the flag off the Tidy routes refuse
    and Admin hides the link; the switch shows while a consent record is stored, "on hold" when it no longer holds.
  - The Tidy confirm doesn't call `mark_checked` (a refused arrange mustn't skip the automatic sync for that
    roster); it calls `record_manual_attempt_outcome` after `confirm_tidy`. The Tidy preview shows no
    unresolved-attempt warning; the confirm refuses with `BLOCKED`'s text. A written result with `release_failed`
    flashes as an error. `Services.spreadsheet_id` (from `LEAGUE_SHEET_ID`, `repr=False`); never rendered.
  - The Update preview: an unresolved arrange attempt shows "An ordering write isn't confirmed yet: check the tab."
    with the confirm disabled.
  - Moved to TO-5: pin the `spreadsheet_id` wiring and `repr=False`, and the `record_manual_attempt_outcome` call;
    the Admin log's wording for arrange codes (REASONS has none, and it doesn't say it was an ordering write).
- **TO-5 (done, `6e58236`), accepted by team-lead:** `auto_update(..., spreadsheet_id=None)` (the route passes
  `svc.spreadsheet_id`; None never arranges).
  - `_keeping` checks the flag first (no I/O), then the ID, then `consent_holds`; with consent, a stored sheet with
    no sync changes goes on to a fresh read; on it a sync refusal is logged first and no arrange is tried; no changes
    means `write_arrange(by="auto")` through `WriteJournal(repo, "auto", "arrange")`.
  - `G0`: the arrange's own read in `prepare_arrange` (§0.7's cost line corrected). Sync with changes but no edits
    still returns None, no arrange, as today.
  - Re-checks in `before_write` and the last check: the flag (`arrange_off`), eligibility (`superseded`,
    `switched_off`), consent (`consent_for`: stored for exactly the plan's identities, the snapshot's binding still
    holding; new code `consent_off`). `before_rebind` checks the identities only (`identity_holds`, also used by
    `confirm_tidy`): consent withdrawn during the write still persists the rebinds, since the cells are written.
  - `REFUSED_BEFORE_POST` (`superseded`, `switched_off`, `arrange_off`, `consent_off`): a last-check code there is
    "refused", not "rejected". `WriteResult.moved`; N = players whose row changed (a tidy-only success reads "0 rows
    moved"). `REASONS` gains `arrange_off`, `consent_off`, `ordering_unverified`, `binding_changed`.
  - `AutoUpdate.kind`/`.moved` stored only for arrange entries; Admin log "· ordering write", "· N rows moved" only
    on a full success. The banner keys on kind + code: green "Ordered your tab: N rows moved (C cells)" only for a
    full success; a written result with `release_failed` shows green plus the release line, as sync does.
  - `record_manual_attempt_outcome(..., kind)`; the Tidy confirm passes "arrange". TO-4b's pins are in.
  - For TO-R4 and TO-6: the redundant attempt check in `_arrange`'s `before_write` (the journal's blocker answers
    first); two weak tests (`test_arrange_codes_have_their_own_wording`,
    `test_the_team_key_of_a_missing_team_never_arranges`); SPEC §4a and DECISIONS record the read cost and
    `consent_off`.
- **TO-F5 (done, `fe74a7d`), accepted by team-lead:** `league_sheet.CONSENT_REV`; `Bindings.consent_rev`;
  `ArrangeUpdate.consent_rev` from the arrange's one snapshot. `sheet_tidy._Consent` adds consent only while the
  document's `consent_rev` equals the plan's, else leaves it off and the rebinds still land: a confirm returns
  `written`/`consent_withdrawn` ("... so it stays off"), zero-edit Keep `refused`/`consent_withdrawn`.
  - `withdraw_consent` bumps `consent_rev` on every withdrawal while a bindings document exists (consent stored or
    not); it bumps the write generation (`sheet_update.bump_generation`, owner and deadline untouched) only when
    consent was stored. A failed generation bump after a successful withdrawal shows success and logs a warning.
  - Collateral, accepted: a sync or Tidy that read `G0` before a withdrawal (consent stored) refuses
    `generation_changed`, and a withdrawal before the automatic arrange's claim logs `generation_changed`, not
    `consent_off`.
  - Keep in order re-checks the attempt blocker after its fresh plan, before the bindings update (attempts are
    another document; a small window remains).
  - The page flashes `consent_withdrawn` as an error with the service's message (not pinned by a route test).
  - The residual window after the last check is accepted (§0.9 "Withdrawing consent").
- **TO-F6 (done, `d16badc`), accepted by team-lead:** `sheet_tidy.consent_may_hold(repo, spreadsheet_id, sheet, tab,
  team_key)` for the cached path. A stored tab with no Google tab ID (an Admin `.xlsx` upload) neither proves nor voids
  consent: the spreadsheet hash, the binding's tab and team, and `tab_rev` decide, and the check then reads fresh. A
  cache with tab IDs keeps the strict `consent_holds`.
  - A recreated tab behind an upload cache costs 2 Google reads and logs `consent_off` once (the arrange's own
    `consent_for` answers, so the code precedence holds); the fresh read replaces the cache, so later checks end on
    the strict cached check. A cache with tab IDs returns None silently in the same case, as before: the two paths
    differ on purpose.
  - An unproven consent with sync refusals and no changes tries no arrange (None), as for stored consent.
  - The `entries[tab] == team_key` check in `consent_may_hold` is belt-and-braces (a rebind also bumps `tab_rev`),
    mirroring `_identity`.
  - Admin reads `load_bindings` once; `Bindings` carries the `CONSENT` record (constant moved to `league_sheet`);
    `_tidy_state` is pure. `consent_stored` is gone.
  - A written arrange with `code is None` and `moved == 0` reads "Tidied your tab (N cells)." (banner) and "·
    Tidied your tab (N cells)" (Admin log); N > 0 keeps "Ordered your tab: N rows moved".
  - Known limit, accepted: with an upload-shaped cache, Admin's switch shows "on hold" (it checks the stored copy)
    while the automatic check arranges; it corrects itself once a live read replaces the cache. TO-6 documents it.
- **TO-F7 (done, `022390f`, comments `ef4c33f`), accepted by team-lead:**
  - The Tidy token signs `{"digest", "consent_rev"}` (the preview's); a bare digest, a missing or extra key, or a
    non-integer revision is refused as too old. `confirm_tidy` and `keep_in_order` take `consent_rev` and `_Consent`
    uses it; the digest is unchanged.
  - `journaled_write`'s last check: the attempt blocker, then `_claim_deadline` (owner and `gen`; replaces
    `_still_claimed`), a lost claim answering `generation_changed` without calling the caller; then the caller's
    `before_post`; then the deadline, judged by a clock read after it. Manual sync and Tidy pass no `before_post`.
  - `consent_for` also requires the document's `consent_rev` to equal the plan's (catches off-then-on).
  - Accepted consequences: a healthy withdrawal before the last check logs `generation_changed` (the bump is seen
    first), not `consent_off`; `consent_off` shows when the bump failed or hasn't landed. TO-6's SPEC text must not
    promise `consent_off` there. An attempt recorded during the caller's `before_post` is no longer seen before the
    send; only an unclaimed (legacy) writer could do that, since a claiming writer is refused by the held claim.
- **TO-6 (done):** `ARRANGE_ENABLED = True`. Only `test_arranging_is_off` relied on the default (the full suite
  with the flag flipped failed nothing else); it became `test_arranging_is_on`. Every test of "off" already patches
  the flag to False, and the suites that test "on" keep their autouse patch to True. New
  `tests/unit/web/test_arranging_on.py`, with no patch: Admin offers Tidy my tab and the switch on the default
  flag, and with no sheet writer (`FHA_SHEET_WRITE` unset) the Tidy page refuses, its POST is 404, no automatic
  trigger is served, the automatic POST is 404 and nothing is written or logged. Hand-broken four ways (the flag,
  Admin's writer check, the Tidy GET's writer check, `auto_writing_available`); each fails it.
  - SPEC §4a: sync's generation refusals are in "Writing" (where the confirm's checks are listed), the manual
    sync's `arrange_unconfirmed` refusal in the attempts paragraph, and "Arranging my tab" after it. The automatic
    withdrawal is described by what is logged: `consent_off`'s reason, or `generation_changed` when the bump is
    seen first (TO-F7). The Admin log's wording is quoted from `admin.html`, which differs from the banner's; the manual confirm's
    `consent_withdrawn` and `ordering_unverified` texts from `sheet_tidy.py` and `sheet_arrange.py`, not the automatic
    path's `REASONS`; an arrange refused for sync refusals says only "Update your tab first" (§0.3's "the sync page
    shows them" is the Update page, not the Tidy page).
    SPEC §7 Admin names Tidy my tab and the switch. DECISIONS "2026-12-10 — Tab order: arranging my tab (PR #36)";
    CLAUDE.md "Stay in scope" gains one clause.
- **TO-F8 (TO-R7's findings):** SPEC §4a and DECISIONS now say what "off" does (stops automatic arranging only;
  an older Tidy confirm refuses `generation_changed` when its read began before a landed bump, else writes and
  leaves consent off), that "on hold" lasts while an identity differs and a rebind's binding revision ends consent
  for good, the read-back's exact checks, the preview's refusal groups and the confirm's first refusal, both Tidy
  confirms' `earlier_unknown` rule, the sort key as `_order` has it (the written Yahoo position, salary descending,
  the written name, the row), and the two-read cost's condition. §0.1 states the flag as True.
  `test_arranging_on.py`'s writer-off test also posts a signed Keep token: 404, no consent.
- **TO-F9 (TO-R8's findings 1 to 3):** TO-R8's wording, team-lead's text: the generation refusal hangs on the claim
  checks (a bump after the last one leaves only the later checks: TO-F10), an older Tidy confirm never turns consent
  back on, an unresolved write blocks the Tidy batch and the Keep save (an arranged tab still reads "Nothing to
  write"), and the one-read end is a refusal in the first fresh plan. SPEC §4a and DECISIONS only.
- **TO-F10 (TO-R9's finding 1):** a bump after a write's last claim check can't change the generation it read, but
  the later checks still apply (the automatic arrange's consent check, the deadline). SPEC §4a and DECISIONS only.
- **TO-3b:** `prepare_arrange` builds `salary_exact` from the fresh `SheetRow.salary_exact`. A rebind whose `how` is
  None stores the row's `RowMatch.how` from the same fresh match.
- **TO-3b:** an attempt record with no `kind` (every record from before this change,
  `services/sheet_update.py:258`) reads as `sync`.
