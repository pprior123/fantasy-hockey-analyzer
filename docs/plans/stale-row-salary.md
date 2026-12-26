# Plan: a dropped player's row never passes its salary to a new player

Status: **draft**, 2026-12-25, for quality-mgr's plan review (SR-P1). The owner needs no review of plans
(2026-11-27); team-lead decides the details below.

The owner's request (2026-12-25, relayed by the operator, `fha-team/docs/relay-2026-12-25-finley-salary.md`): he
dropped Ryan Nugent-Hopkins and added Quinn Finley, whose cap hit the app didn't know. Finley now sits in
Nugent-Hopkins's row with Nugent-Hopkins's salary, Admin says the tab "matches", and setting Finley's cap hit "just
didn't do anything".

## 1. Root cause (from the code; reproduced on a synthetic sheet at `a8dc171`)

1. The automatic update refused, rightly: "Quinn Finley's cap hit is unknown" (`domain/sheet_update.py`, `plan_update`).
2. Admin still listed the old row as "not on the Yahoo roster", with three suggestions. `suggest` takes 20 points off
   players already on a row, so the one player on no row, Finley, ranks high whatever the name.
3. A tap on that suggestion (`/admin/sheet/confirm` → `confirm_row`) bound the old row's key to Finley. It overwrote
   the stored binding that said the row was another player's.
4. Roster sync then had nothing to change, so the next check arranged the tab. `sheet_arrange._tidy` writes the bound
   player's name, position and team and keeps the row's salary, by design.
5. The sheet wins for a player on a row (SPEC §4), so the stored cap hit was saved and never shown or used.

The log fits only this order. Its entry is an ordering write that says "tidy Finley, Quinn", and an arrange runs only
when the row is already matched to him. A row the app had added for him would already be tidy and would read "move".
So a mistaken 5,125,000 override (the relay's second addendum) isn't the cause: the amount is the old row's own. A
combined update and ordering write doesn't exist either (one batch per check, update first), and an automatic update's
entry does name its drops and adds. What the log does miss is every successful **manual** write (§2.5).

Not proven from stored state: the tap itself. The binding's `how` would read `confirmed`; team-lead can't read
production. The fix doesn't depend on it, since no other path in the code can bind that row to him (the names share
nothing the cascade or a seeded alias matches).

## 2. Decisions

### 2.1 A row known to be another player's can't be matched to a new one (SR-1)

- `match_tab` marks a row **left** when its stored binding names a player who isn't on the tab's roster and the
  cascade matches the row to nobody. `RowMatch.left: bool = False`.
- **Confirm refuses a left row**, on every tab. The page shows the reason in place of the suggestions and the chooser,
  as `shared_key` does now: "Row N belongs to a player who left this roster, so it can't be matched to another player:
  the old salary would come along." On the owner's tab it adds a link: "Update my tab drops it and adds the new player".
- **On the owner's tab, the stale-row hint also refuses** (the row plainly names one player outside the roster, and no
  roster name scores 90). It covers a row with no stored binding, e.g. after the tab was unbound and bound again. On the
  other tabs the hint stays a hint: the owner can't edit them, and a manager's wrong name must stay matchable.
- One reason, computed in `review_tab` (`ReviewRow.stale: str | None`), serves the page and the endpoint. Order of
  refusals: not on the tab, not up for review, shared key, stale, not on the roster.
- **The writer treats a left row as dropped** (`unmatched`), also when the cascade says REVIEW or AMBIGUOUS. Otherwise
  the plan would ask to "confirm it in Admin", which now refuses. The automatic path still needs its distinct stored
  binding for the drop, which a left row has.
- A way out always exists: Update my tab drops the row and adds the player, or the name is corrected in the sheet.

Not changed: a row the cascade itself matches by name to a roster player, though its stored player left (two players
with one name). It needs a namesake swap on one team; if the new player's cap hit is known, §2.2 shows it.

### 2.2 A salary that disagrees with the known cap hit is a discrepancy (SR-2, SR-3)

- **Known cap hit:** what the app would write for the player today: the owner's override, else the bound CSV row
  (`load_free_agent_salaries`, already `Member.aav`). None known: nothing to compare.
- Pure `salary_gaps(rows, layout, roster) -> tuple[SalaryGap, ...]` in `domain/sheet_update.py`: each matched row, counted
  or in the IR block, whose salary is missing or differs by more than $1 (the parser and the CSV round separately).
  `SalaryGap(row, player_id, name, sheet, known)`.
- **The owner's tab only.** The owner can't edit the other tabs and wants no audit of them (2026-12-10).
- `TabReport.salary_gaps`, filled where the reports and the free-agent salaries meet (`load_salaries`). It counts in
  `has_discrepancies`, so Admin says "needs a look", not "matches", and Rosters and League show their badges.
  `hidden_note` returns None when there is a gap.
- Admin lists each gap: "Row 15, Finley, Quinn: the sheet says $5,125,000, the known cap hit is $980,000", linking to
  the update preview (§2.3), and "If the sheet is right, set the cap hit to its amount" (which removes the gap).

### 2.3 Correcting a row's salary: asked for each time, never standing (SR-2, SR-3)

- `plan_update(..., priced: Collection[str] = ())`: player IDs whose row salary the owner asked to correct. For each that
  has a gap, the plan sets the salary cell to the known cap hit, also when the row moves to or from IR in the same plan.
  `Change("salary", name, row, row)`. IDs without a gap are ignored, as unknown ticks are. A row with a formula refuses.
  The cap check, the guard and `payroll_after` apply as to any edit.
- The amount comes from the store, never from the URL or form.
- The Update page lists every gap with a tick, "Set row 15 to $980,000 (now $5,125,000)": the same GET form as "drop
  this row", parameter `price=<player_id>`. The confirm carries the ticks, and the digest covers them. With only gaps,
  the page says the players match but N salaries differ, not "matches … Nothing to change".
- The write is the existing one: fresh roster, fresh sheet, same digest, generation, protections, one batch, read-back.
- **Automatic paths never pass `priced`.** The sheet stays the source of truth, so an old override can't undo a hand
  fix. A fix the owner makes by hand simply closes the gap.

### 2.4 Cap hit edit says what happened (SR-4)

After saving, by the player's place in the stored sheet:

| The player | Result |
|---|---|
| on the owner's tab, amounts differ | to the update preview with him ticked: "Cap hit set to $980,000. Row 15 of your tab says $5,125,000: confirm below to change it." |
| on the owner's tab, same amount | "Cap hit set to $980,000, the same as row 15 of your tab." |
| on another tab, amounts differ | "Cap hit saved, but row N of <tab> says $X and the sheet wins, so the app keeps showing $X." |
| on the owner's roster, in no row | "Cap hit set to $980,000. Your tab will be checked again." (§2.5) |
| anyone else | as now |

The preview reads the sheet afresh, so if the owner already fixed the cell by hand there is nothing to tick or write.
The search result shows a stored override next to a sheet salary ("sheet; your cap hit $980,000"), with Clear.

### 2.5 Check again, and log manual writes (SR-4)

- **Check again:** the automatic check runs once per Yahoo fetch, so a cap hit set after a "cap hit is unknown" skip waited
  for the next fetch. Setting a cap hit for a player on the owner's roster, or a CSV import that changed something, now
  clears the checked mark (`sheet_auto.clear_checked`). The page after the redirect asks for the check again under all
  its usual conditions. A storage failure there is logged only; the cap hit is saved.
- **Manual writes in the log:** `record_manual_attempt_outcome` also records every manual write that succeeded
  (an update or a Tidy), with its changes, shown as "manual write" as the template already does. The 50-entry limit stays.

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

1. **SR-1, stale rows.** `league_sheet.py`, `match_review.py`, `sheet_update.py` (`_row`, `reviews`), `routes/admin.py`,
   `admin.html`; SPEC §6. The regression test plays the whole story: skip for an unknown cap hit, confirm refused with
   nothing stored, cap hit set, next check drops the old row and adds the new player at the known cap hit. Also: other
   tabs refuse a left row but not a hinted one; a returned player's row binds again; a left row in REVIEW is dropped
   without a tick; a typo row with no other owner still confirms.
2. **SR-2, domain, test first.** `salary_gaps`, `priced`, the `salary` change. mutmut on `domain/sheet_update.py`.
   Dormant: no caller yet.
3. **SR-3, the report and the preview.** `TabReport.salary_gaps`, badges, Admin's list, the Update page's ticks, digest and
   confirm; SPEC §4a, §7. Tests: an automatic check with a gap writes no salary; an arrange with a gap keeps it.
4. **SR-4, Cap hit edit, check again, the log.** §2.4 and §2.5; SPEC §4a, §6; the DECISIONS entry.

No stored format changes, so no migration. A preview opened before the deploy is refused once by its digest.

## 6. Open questions

None that block. The operator may check that the stored binding for Finley's row reads `confirmed` (§1).

## 7. Review triage

(SR-P1 to come.)
