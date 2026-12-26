# Plan: a dropped player's row never passes its salary to a new player

Status: **draft v2**, 2026-12-25, after quality-mgr's plan review (SR-P1: not ready, 9 findings, all accepted; triage
in §7). SR-P2 re-checks it. The owner needs no review of plans (2026-11-27); team-lead decides the details below.

The owner's request (2026-12-25, relayed by the operator, `fha-team/docs/relay-2026-12-25-finley-salary.md`): he
dropped Ryan Nugent-Hopkins and added Quinn Finley, whose cap hit the app didn't know. Finley now sits in
Nugent-Hopkins's row with Nugent-Hopkins's salary, Admin says the tab "matches", and setting Finley's cap hit "just
didn't do anything".

## 1. Likely cause (from the code; the sequence is reproduced on a synthetic sheet at `a8dc171`)

1. The automatic update refused, rightly: "Quinn Finley's cap hit is unknown" (`domain/sheet_update.py`, `plan_update`).
2. Admin still listed the old row as "not on the Yahoo roster", with three suggestions. `suggest` takes 20 points off
   players already on a row, so the one player on no row, Finley, ranks high whatever the name.
3. A tap on that suggestion (`/admin/sheet/confirm` → `confirm_row`) bound the old row's key to Finley. It overwrote
   the stored binding that said the row was another player's.
4. Roster sync then had nothing to change, so the next check arranged the tab. `sheet_arrange._tidy` writes the bound
   player's name, position and team and keeps the row's salary, by design.
5. The sheet wins for a player on a row (SPEC §4), so the stored cap hit was saved and never shown or used.

This order reproduces the production log: the skip, then an ordering write that says "tidy Finley, Quinn" and keeps the
salary. An arrange runs only when the row is already matched to him, and update and ordering are never one batch.

What the log can't show is **how** the row was matched. The other candidate is a manual Update my tab after a
mistaken 5,125,000 cap hit (the relay's second addendum): successful manual writes aren't logged. It would also need
Yahoo's position or team text to change before the arrange, since a row the app has just added is already tidy and
would read "move". So it is less likely, not excluded. The stored binding's `how` would settle it (`confirmed` or
`written`); team-lead can't read production. The fix covers both: §2.1 the match, §2.3 and §2.4 the wrong amount, §2.5
the missing log entry.

The review found a third way in, also reproduced: the cascade itself hands a departed player's row to a new player when
they share a surname (a surname-only row), a whole name, or a stored alias (SR-P1 F1).

## 2. Decisions

### 2.1 A departed player's row is never matched to another player (SR-1)

- **left:** the row's stored binding names a player who isn't on the tab's roster now. `match_tab` sets
  `RowMatch.left` and keeps the stored entry on the match (`RowMatch.stored`).
- **The owner's tab** (`team.is_mine`): a left row is never matched, by the cascade, an alias or a confirm.
  - The cascade matches nobody: the row stays `unmatched`, so it is a drop, as today.
  - The cascade matches, or says REVIEW or AMBIGUOUS: the row becomes REVIEW with those candidates. Nothing is saved for
    it, and it doesn't count as taking the player. **No automatic path writes it** (SR-P1 F2): the stored entry may be
    old and the row retyped by hand. The owner decides, with two ways out, both said in the message:
    **"drop this row"** on Update my tab (drop and add at the known cap hit, in a preview), or writing the player's full
    name in the sheet (a new key, so the row matches afresh with the salary it holds). For a namesake only the first.
- **Other tabs:** the cascade still re-matches a left row by name, as today: the manager keeps that row, the app never
  writes it. A left row the cascade can't match refuses a confirm.
- **The stale-row hint refuses too, on the owner's tab only** (the row plainly names one player outside the roster, no
  roster name scores 90). It covers a row with no stored entry. On other tabs it stays a hint: a manager's wrong name
  must stay matchable.
- One reason from `review_tab` (`ReviewRow.stale: str | None`) serves the page, in place of the suggestions and the
  chooser, and the endpoint. Refusal order: not on the tab, not up for review, shared key, stale, not on the roster.

| Where | Text |
|---|---|
| Admin, the owner's tab | "Row N belonged to a player who isn't on your roster now, so it can't be matched: the old salary would come along. **Update my tab** can drop it, or write the player's full name in the sheet." (linked) |
| Admin, another tab | "Row N belonged to a player who isn't on this roster now. Only the tab's manager can fix it, by changing the name in the sheet." |
| Update my tab's refusal, a left row in REVIEW | "row N (<name>) belonged to a player who left: tick “drop this row”, or write the player's full name in the sheet" |
| Tidy's refusal, a left row or any row the sync plan would drop | "Row N isn't matched to your roster: open Update my tab" (today's "confirm it in Admin" stays for a row Admin can confirm) |

- A hint-only row that the writer calls REVIEW keeps its "drop this row" tick, and its refusal names the tick first.
- `TabRow.left` carries the flag to the planners' messages; it changes no edit.
- **`confirm_row` also checks the entry:** it writes only if the row's stored entry is still the one the owner's report saw
  (`RowMatch.stored`, absent counts), in the same compare-and-set as the tab binding.

Known limits: unbinding a tab forgets its row entries, as it must (they belong to the old roster). After that the hint
still covers a full name, but a surname-only row or a namesake has no evidence left; §2.2 shows it if the cap hit is known.

### 2.2 A salary that disagrees with the known cap hit is shown (SR-3, SR-4)

- **Known cap hit:** what the app would write for the player today: the owner's override, else the bound CSV row
  (`load_free_agent_salaries`, already `Member.aav`). None known: nothing to compare. It is **advisory**: the sheet still
  wins everywhere the app shows a salary (SPEC §4).
- Pure `salary_gaps(rows, layout, roster) -> tuple[SalaryGap, ...]` in `domain/sheet_update.py`: each matched row, counted
  or in the IR block, whose salary is missing or differs by more than $1 (the parser and the CSV round separately).
  `SalaryGap(row, player_id, name, sheet, known)`. The service adds the **source**: "your cap hit" or "the salary CSV".
- **The owner's tab only.** The owner can't edit the other tabs and wants no audit of them (2026-12-10).
- `TabReport.salary_gaps`, filled where the reports and the free-agent salaries meet (`load_salaries`). It counts in
  `has_discrepancies`, so Admin says "needs a look", not "matches". `hidden_note` returns None when there is a gap; a
  hidden row beside it still shows none of its cells.
- **Every badge leads to the explanation:** Rosters already links to Update my tab. League's badge becomes that link on the
  owner's row and `/admin#discrepancies` on the others.
- Admin lists each gap: "Row 15, Finley, Quinn: the sheet says $5,125,000, your cap hit says $980,000", with a link to the
  preview (§2.3) and what to do if the sheet is right: for "your cap hit", clear or change it; for "the salary CSV",
  import a newer one.

### 2.3 Correcting a row's salary: asked for each time, never standing (SR-2, SR-3)

- `plan_update(..., priced: Collection[str] = ())`: player IDs whose row salary the owner asked to correct. For each that
  has a gap, the salary cell gets the known cap hit. IDs without a gap are ignored, as unknown ticks are.
- **With a move to or from IR in the same plan** (SR-P1 F4): the destination gets the known cap hit, not the copied one. A
  priced row with no salary number may move; an unpriced one still refuses. PAYROLL counts the new amount only inside
  the range. The changes are the move, then `Change("salary", name, from_row, to_row)`; without a move both rows are the same.
- A formula in the row refuses, priced or not. The cap check, the guard and `payroll_after` apply as to any edit.
- The amount comes from the store, never from the URL or form.
- The Update page lists every gap, with its source and a tick: "Set row 15 to $980,000 (now $5,125,000)", in the same GET
  form as "drop this row", parameter `price=<player_id>`. The confirm carries the ticks, a refused or failed confirm
  returns with them, and the digest covers them, so a changed cap hit or sheet needs a new preview. With only gaps, the
  page says the players match but N salaries differ. The template gets its own line for the `salary` action.
- The write is the existing one: fresh roster, fresh sheet, same digest, generation, protections, one batch, read-back. A
  lost answer over a cell that held text stays "unknown", as today.
- **Automatic paths never pass `priced`.** So an old override can't undo a hand fix: at most the gap stays listed.

### 2.4 Cap hit edit says what happened (SR-5)

| The player, in the stored sheet | After saving |
|---|---|
| on the owner's tab | to the update preview with him ticked. The flash says only what is certain: "Cap hit set to $980,000." |
| on another tab | "Cap hit set to $980,000, but <tab>'s row N said $X when the sheet was last read, and the sheet wins: the app keeps showing that." (no "but" when equal) |
| anyone else | as now |

The **preview** explains the rest from its own fresh read (SR-P1 F5): the gap with its tick and Confirm; or "Finley, Quinn:
the sheet already says $980,000"; or that he is in no row; or the existing notes for a stored copy, writing off, or a
refusal. The search result shows a stored override next to a sheet salary ("sheet; your cap hit $980,000"), with Clear.

### 2.5 Check again, and log manual writes (SR-5, SR-6)

- **Check again:** the automatic check runs once per Yahoo fetch, so a cap hit set after a "cap hit is unknown" skip waited
  for the next fetch. **Any** saved cap hit, or a CSV import that changed something, now clears the checked mark
  (`sheet_auto.clear_checked`), after the save. No roster test: the check may have seen a player the cached roster doesn't
  have yet (SR-P1 F6). The cost is one roster read on the next eligible page.
  - A check in flight marks first and reads the cap hits later: if the mark came after the clear, it sees the new cap hit;
    if before, the clear stands and the next eligible page checks again.
  - All the usual conditions stay (switch, TTL, attempts). While an earlier write is unresolved the check skips and uses up
    its mark, as today; the next fetch checks again. The preview page never triggers a check; a later page does.
  - So no text promises a check. Its own banner reports it. A storage failure while clearing is logged only.
- **Manual writes in the log** (SR-P1 F7): every manual write that reached Google or may have is recorded under its attempt
  ID: `written` when verified, `unknown` when it was applied but not verified or its answer was lost.
  `WriteResult.changes` is set for all of these, and the log stores it for `unknown` too, shown as "attempted: …". One entry
  per attempt; the expired-attempt entry is skipped when one exists, as today. The 50-entry limit stays.

## 3. Reuse check

| Piece | Existing | Choice |
|---|---|---|
| Refusing a confirm, on page and endpoint | `shared_key`, `ReviewRow.shared` | same pattern |
| Owner ticks a preview | `ticked` in `plan_update`, digest, page | same pattern, a second collection |
| The known cap hit | `load_free_agent_salaries`, `Member.aav` | reuse |
| Writing a cell | `write_update` | reuse unchanged but for the parameter |
| Log entry for a manual write | `AutoUpdate(source="manual")` | reuse |

## 4. Alternatives

- **Write the cap hit during the tidy.** Rejected: arranging promises unchanged salaries and PAYROLL, and here the cap
  hit was unknown, so it had nothing to write.
- **Overrides always beat the sheet.** Rejected: an override set months ago would undo a manager's or the owner's fix at
  every check.
- **Refuse every confirm whose name is far from the player's.** Rejected: messy names on other tabs are why the chooser
  exists.
- **Let Cap hit edit write the cell at once.** Rejected: every manual write has a preview of the cells and the payroll.

## 5. Phases (one task, one commit, each green)

Every phase edits the SPEC sentences it makes wrong, in its own commit.

1. **SR-2 (first: independent and dormant), domain, test first.** `salary_gaps`, `priced`, the `salary` change; mutmut on
   `domain/sheet_update.py`. Tests: both move directions, priced and unpriced; blank and text salaries; formula and cap
   refusals; a second gap left alone; IR amounts not in PAYROLL.
2. **SR-1, left rows.** `league_sheet.py`, `match_review.py`, `sheet_update.py` (service and domain message),
   `sheet_arrange.py` (message), `routes/admin.py`, `admin.html`. The regression test plays the whole story: skip, confirm
   refused with nothing stored, cap hit set, next check drops the old row and adds the new player at the known cap hit.
   Also: a surname, a namesake with another Yahoo ID and an alias are not matched on the owner's tab; F2's retyped row is
   never written automatically; the tick resolves it; another tab still re-matches by name and refuses an unmatched left
   row; a returned player's row binds again; a plain typo row still confirms; a changed entry stops a confirm. Tests that
   change: `test_admin.py` hint page and confirm forms, `test_sheet_auto.py` "suppressed save" (the owner's tab no longer
   auto-saves such a row). `test_league_sheet_service.py`'s re-match tests use another tab and stay. SPEC §4a (review
   refusals, Tidy's message), §6 (automatic match, which rows, the hint).
3. **SR-3, the preview.** `prepare_update`/`write_update(priced=)`, digest, the Update page and confirm; SPEC §4a, §7. Tests:
   a changed override or sheet between preview and confirm; a rejected confirm keeps the ticks; a lost answer; an automatic
   update and an arrange with a gap leave every **player's** salary as it was (cells move, amounts don't).
4. **SR-4, the report and the badges.** `TabReport.salary_gaps`, sources, Admin's list, League's links; SPEC §4 (advisory),
   §4a discrepancy report, §7.
5. **SR-5, Cap hit edit and check again.** §2.4 and §2.5; SPEC §4a (when a check runs), §6 (the edit is no longer only for
   free agents), §7. Tests: already fixed, moved, not on the tab, writing off; both orders around the mark, an unresolved
   attempt, the TTL, the switch off.
6. **SR-6, the manual log.** §2.5; SPEC §4a, §7; the DECISIONS entry for the whole plan.

No stored format changes beyond `changes` on an `unknown` log entry, so no migration. A preview opened before the deploy
is refused once by its digest.

## 6. Open questions

None that block. The operator may check the stored binding's `how` for Finley's row (§1).

## 7. Review triage

### SR-P1 (v1, quality-mgr, 2026-12-25, at `301370f`): not ready, 9 findings (2 High, 6 Medium, 1 Low), all accepted

| # | Sev. | Finding | Triage |
|---|---|---|---|
| F1 | High | The cascade still hands a left row to a new player (surname, namesake, alias); §1 overclaims | Accepted; all three reproduced. §2.1 blocks them on the owner's tab; §1 reworded. After an unbind and rebind there is no evidence to keep: recorded as a limit |
| F2 | High | Turning REVIEW into a drop could overwrite a retyped row; the confirm doesn't check the entry | Accepted. Such a row stays REVIEW and needs a tick; `confirm_row` compares the stored entry |
| F3 | Med. | Refusals need a way out on each tab | Accepted: the text table in §2.1 |
| F4 | Med. | Pricing plus an IR move is undefined | Accepted: §2.3 |
| F5 | Med. | The flash states the stored row as live | Accepted: §2.4, the preview explains |
| F6 | Med. | "Check again" misses a player the cache doesn't have; in-flight order | Accepted: any saved cap hit clears the mark; order defined; no promise in the text |
| F7 | Med. | Applied but unverified manual writes stay unexplained | Accepted: §2.5 |
| F8 | Med. | League's badge goes nowhere; the amount needs a source | Accepted: §2.2; the "set the cap hit to the sheet's" advice is gone |
| F9 | Low | SPEC edits and flipped tests per phase | Accepted: §5 |
