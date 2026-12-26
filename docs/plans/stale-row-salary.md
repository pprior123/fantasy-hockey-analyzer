# Plan: a dropped player's row never passes its salary to a new player

Status: **approved** (v4.2), 2026-12-25, after quality-mgr's SR-P1 to SR-P4 (17 findings, all accepted; triage in §7).
v4.2 adds three rules to §2.1 from the implementation review SR-R1.
The owner needs no review of plans (2026-11-27); team-lead decides the details below.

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
- **The owner's tab** (`team.is_mine`): a left row is never matched, by the cascade, an alias or a confirm. No exception.
  - The cascade says UNMATCHED: the row stays `unmatched`, so it is a drop, as today.
  - The cascade matches, or says REVIEW or AMBIGUOUS: the row is **disputed**. It becomes REVIEW with those candidates,
    doesn't count as taking the player, and no automatic path writes it (SR-P1 F2): it may have been retyped by hand.
- **A disputed row's entry is replaced by one that names nobody:** `{"player_id": "", "how": "disputed"}`, in
  `tab_reports`' compare-and-set, only while the entry is still the one read. It takes the place of today's deletion on this
  tab, and needs no new field:
  - **It is saved by its own branch, before the "is this player bound elsewhere" test** (SR-P4 F1). That test compares
    player IDs, so a second disputed row would look like the first one's player and lose its entry. Two rows can be
    disputed on one tab, in one read or in successive ones.
  - It never becomes a match's `player_id`: `match_tab` asks for a non-empty stored ID before looking at the roster.
  - `""` is on no roster, so the row stays left, also when the old player returns (SR-P3 F2). An undisputed left row whose
    player returns binds again, as today.
  - It proves no drop: `load_row_bindings`, which feeds the automatic guard, leaves it out. If the matching player leaves
    too, the automatic check still refuses (SR-P2 F1).
  - An arrange planned before the dispute sees a changed entry (another player, another `how`), so its rebind conflicts
    and nothing is overwritten.
  - Only the app's own write of that key (`bind_written_rows`) or unbinding the tab replaces it.
  - **Only a check made with a roster just read from Yahoo and a sheet just read saves it** (SR-R1 F3): the automatic check's
    and a manual confirm's own plan. A page works from the cached roster, which can be older than the row the app has just
    added; it shows the row as disputed and saves nothing.
  - **It stops a write that is about to be sent** (SR-R1 F1). In the last check before sending, an arrange compares the
    current entries of its rows by the rebinds' own rule, and the automatic update runs its dropped-player check again. If
    either fails, nothing is sent. The check after the write stays, for a change that lands later still.
- **The way out is Update my tab:** "drop this row" drops it and adds the player at the known cap hit, in a preview from a
  fresh sheet and roster. A row retyped by hand gets the same tick; its cap hit must be known, as for any add.
- **Other tabs:** the cascade still re-matches a left row by name, as today: the manager keeps that row, the app never
  writes it. A left row the cascade can't match refuses a confirm.
- **The stale-row hint blocks the same way, on the owner's tab only** (the row plainly names one player outside the roster, no
  roster name scores 90). It covers a row with no stored entry. On other tabs it stays a hint: a manager's wrong name
  must stay matchable.
  - On the owner's tab an outdated NHL team doesn't hide it (SR-R1 F2): if nobody by that name is on the row's team, exactly one
    player outside the roster by that name on any team is enough.
- One reason from `review_tab` (`ReviewRow.stale: str | None`) serves the page, in place of the suggestions and the
  chooser, and the endpoint. Refusal order: not on the tab, not up for review, shared key, stale, not on the roster.

| Where | Text |
|---|---|
| Admin, the owner's tab | "Row N looks like another player's, so matching it would bring the old salary along. **Update my tab** drops it and adds the new player." |
| Admin, another tab | "Row N belonged to a player who isn't on this roster now. Only the tab's manager can fix it, in the sheet." |
| Update my tab's refusal, a left row in REVIEW | "row N (<name>) may be another player's: tick “drop this row” to add the new player at the known cap hit" |
| Tidy's refusal, a row whose tidied name is a disputed key | "row N's tidied name was another player's row: unbind your tab in Admin and bind it again" (today it would name nobody) |
| Tidy's refusal, any unmatched row | "Row N needs a match: confirm it in Admin, or drop it on Update my tab" |

- A hint-only row that the writer calls REVIEW keeps its "drop this row" tick, and its refusal names the tick first.
- `TabRow.left` carries the flag to the sync planner's message; it changes no edit.
- **A namesake whose four cells are identical, salary included** (SR-P2 F3): the tick changes no cell, so there is nothing to
  confirm. The preview says "Row N already holds these values. To match it, unbind your tab in Admin and bind it again. That
  forgets every row you confirmed on it and turns off Keep my tab in order: check the matches in Admin, then Tidy again",
  not that writing is off. A plan with refusals still shows its refusals. The salary is right either way, and two such
  players swapped on one team is too rare for a path of its own.
- **`confirm_row` also checks the entry:** it writes only if the row's stored entry is still the one the owner's report saw
  (`RowMatch.stored`, absent counts), in the same compare-and-set as the tab binding.

Known limits: unbinding a tab forgets its row entries, as it must (they belong to the old roster). After that the hint
still covers a full name nobody on the roster has, but a row the cascade matches (surname, namesake, alias) has no
evidence left; §2.2 shows it if the cap hit is known.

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
   never written automatically, also after the matching player leaves; the tick resolves it; a returned player gets an
   undisputed row back but never a disputed one; a dispute recorded while an arrange runs is not overwritten; a namesake with
   identical cells gets the preview's text, and unbinding and binding matches it; another tab still re-matches by name and refuses an unmatched left
   row; a plain typo row still confirms; a changed entry stops a confirm. Tests that
   change: `test_admin.py` hint page and confirm forms, `test_sheet_auto.py:564` "suppressed save": its entry now names nobody instead of
   being deleted, and **its no-write and `unidentified_drop` assertions stay**. `test_league_sheet_service.py`'s re-match tests use another tab and stay. SPEC §4a (review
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

Stored additions: a row entry may name nobody (`disputed`), and an `unknown` log entry may hold `changes`. No migration. A preview opened before the deploy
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

### SR-P2 (v2, quality-mgr, 2026-12-25, at `3f4e642`): not ready, 3 findings (1 High, 2 Medium), all accepted

SR-2 (§2.3, `salary_gaps`) was cleared to build. F1 was reproduced by the reviewer.

| # | Sev. | Finding | Triage |
|---|---|---|---|
| F1 | High | A kept entry the cascade contradicted can prove an automatic drop once the matching player leaves | Accepted: the entry is marked disputed; it blocks the match but proves no drop |
| F2 | Med. | "Write the full name" keeps the old salary; Tidy's text misses a hint-only row | Accepted: that advice is gone; Tidy names both routes for every unmatched row |
| F3 | Med. | A namesake with identical cells has no way out (no edits, no confirm) | Accepted, by a narrower rule: a match is allowed when the known cap hit equals the row's salary |

### SR-P3 (v3, quality-mgr, 2026-12-25, at `e4409a1`): not ready, 2 findings (both High), both accepted by removing the cause

| # | Sev. | Finding | Triage |
|---|---|---|---|
| F1 | High | The equal-salary match can approve a stored amount the live sheet no longer has | Accepted: the exception is gone. v3's reason for it, the identical namesake (SR-P2 F3), is a stated case with a recovery that exists today |
| F2 | High | A disputed row binds again when its old player returns; the arranger can't see the mark | Accepted: the entry names nobody instead of carrying a mark |

### SR-P4 (v4, quality-mgr, 2026-12-25, at `7a8cc4c`): ready with changes, 3 findings (1 High, 2 Medium), all accepted

| # | Sev. | Finding | Triage |
|---|---|---|---|
| F1 | High | The existing save would delete a second disputed entry | Accepted: its own save branch, and tests with two disputed rows |
| F2 | Med. | Tidy's key refusal would print an empty name | Accepted: its own text |
| F3 | Med. | Unbinding resets the whole tab's confirmations and the consent | Accepted: the preview says so |

### SR-R1 (implementation of SR-2 and SR-1, quality-mgr, 2026-12-25, at `be168e0`): changes needed, 3 findings (2 High, 1 Medium), all accepted

SR-2 has no finding. All three are fixed in SR-F1; the rules are in §2.1.

| # | Sev. | Finding | Triage |
|---|---|---|---|
| F1 | High | A dispute recorded after the first guard doesn't stop either automatic writer; after an arrange the row's new key can match a namesake with the old salary | Accepted; realistic harm low (it takes a second fresh check within the same seconds, once F3 is fixed), but the fix is one check before sending in each writer |
| F2 | High | After unbinding, a full off-roster name with an outdated NHL team gets no hint, so a confirm passes the salary on | Accepted; it needs an unbind and a tap on a wrong suggestion. The owner's tab ignores the team when nobody on it has the name |
| F3 | Med. | A page with an older cached roster replaces a valid new entry with a permanent dispute | Accepted; reproduced by team-lead. It takes a similar name (a namesake, a surname-only row, the same surname and first letter), not just a shared surname. Only fresh checks save it now |
