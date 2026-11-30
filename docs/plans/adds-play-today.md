# Plan: a player added today can play today

Status: **implemented**, 2026-11-30 (AT-1, AT-2; notes in §5). Approved 2026-11-30 after quality-mgr's plan review
(AT-P1: ready with changes, 5 findings, all accepted; triage in §4). The owner needs no review of plans.

## The report

The owner (2026-11-30, relayed by the operator): "there is a mistake in a few places in the app where it is assumed I
cannot add a player today and have him play today, in fact, I can in our league." League 8076 fact (owner,
2026-11-28): roster moves take effect at once. So a free agent added today can start today if his game hasn't begun.

The weekly suggester (PR #32) left today out: "today's lineup is set, and whether an add made today can still play
today is a Yahoo setting the app doesn't read" (DECISIONS 2026-11-27, "Horizon and today"). The owner has now told us
the setting, so today comes back in.

## Where the app assumes "from tomorrow"

Found by grepping `src`, `tests`, `docs/SPEC.md` and `docs/DECISIONS.md` for today / tomorrow / "lineup is set" /
`days=1`, and by reading every caller of `horizon`.

| Place | What it does now |
|---|---|
| `src/fha/services/suggest.py:88-100` `horizon` | This week starts at `max(week_start, tomorrow)`; next week at the later of its start and tomorrow. |
| `src/fha/services/suggest.py:5-6, 89-90` | Docstrings: "from tomorrow", "Today is left out". |
| `src/fha/web/templates/suggest.html:25` | "(today is left out: its lineup is set)". |
| `src/fha/web/routes/rosters.py:193-206` `_replace_week` | Replace's This week / Next week chips use the same `horizon`, so Week +, Starts and Gm start tomorrow. |
| `src/fha/web/routes/rosters.py:151-155` | Replace's `game_totals` (Gm) via `suggest.games` over the same days. |
| `docs/SPEC.md:674-675` (§7.2 Suggest adds) | "from tomorrow to the week's end (today's lineup is set), or next week from the later of its start and tomorrow". |
| `docs/DECISIONS.md:2873-2877` | "Horizon and today" paragraph of the 2026-11-27 weekly suggester entry. |
| `tests/unit/services/test_suggest.py:130-150` | `test_this_week_runs_from_tomorrow_to_the_week_end`, `test_the_last_day_of_the_week_leaves_no_days`, `test_next_week_starts_tomorrow_when_yahoo_still_reports_the_old_week`. |
| `tests/unit/services/test_suggest.py:499, 549` | `plan_week` tests that pin the loaded slates (`[SAT, SUN]`) and the rollover after Saturday midnight (`(SUN,)`) (AT-P1 #3). |
| `tests/unit/web/test_suggest_page.py:99, 186, 265, 399` | Page tests that pin the horizon text ("This week: Sat Nov 28 to Sun Nov 29"), "No days left this week." on the last Sunday, Replace's schedule calls (`[SAT, SUN]`), and the demo page's clock (AT-P1 #3). |
| `src/fha/services/suggest.py:252, 266` and `src/fha/web/routes/rosters.py:151-155, 206`, `replace.html:53` | Starts' denominator: Suggest shows `len(add_days)`, Replace `games(fa, playing)`, both independent of the drop; Replace's candidate list (`add_candidates`) ignores the drop (AT-P1 #1). |

Checked and **not affected** (no add-timing logic):
- Matchup "Free agents who help here" (`routes/matchup.py` `free_agents`, `free_agents_by_need`): sorts by
  `need_score`, no dates.
- Replace **Any time** (the default): no schedule read.
- Players **Tonight** / **Tonight + tomorrow** and the Rosters Tonight count and Gm: already about today's slate;
  they show games, not adds.
- The automatic tab update: unrelated to add timing.
- `docs/plans/weekly-suggester.md`: a historical plan; it stays as written, superseded by this plan and DECISIONS.

## 0. Decisions

| Question | Decision |
|---|---|
| Horizon start | This week: `max(week_start, today)` to `week_end`. Next week: `max(week_start, today)` to its end. The stale-next-week rule (`week_start <= today`: adds left unknown) is unchanged. A week whose end is before today has no days, as now. |
| "Started" | A game today has **started** when its `start_utc` is at or before the clock's now (`start_utc <= clock.now()`). A started game is over for planning: in progress or final, nobody can be put into or out of it. A game with **no start time** (`start_utc` None) counts as **not started**: the NHL feed always gives one for regular-season and playoff games, and dropping a real game would understate a whole day. Only today's slate is split; later days are whole. |
| An add whose game today has started | Today is not one of his game days. His Gm / "Starts N of M" count leaves it out. |
| My players whose game today has started | **Locked for today.** Yahoo locks a player's slot at his game's start. If the snapshot shows him in a starting slot type (C, LW, RW, D), that slot is held for today: today's capacity of that type is one less, in both the lineup now and the lineup with the swap. If he is on BN (or any other non-starting slot), he is out today. Either way he is not in today's player list, so the optimizer can't move him and an add can't take his slot. |
| My players whose game today hasn't started | As now: the best lineup over the slots left. The owner sets his lineup daily, so the app assumes he starts the best of them. |
| A drop whose game today has started | **Assumption, the direction that understates:** the swap can't count today. Whether Yahoo lets a manager drop a player whose game has started is not something the app or the owner has told us. So with such a drop, the add's today game is not counted (his later days are). With an open spot (no drop) or a drop whose game hasn't started, the add counts today if his game hasn't started. What would confirm or change this: the owner trying to drop a started player in Yahoo. Recorded as an assumption in DECISIONS. |
| Starts "N of M" (AT-P1 #1) | M is the add's **eligible** game days **for the pair**: his game days, less today when his game has started or when the drop's has. The same set prices the gain and is shown as M, on both pages. Suggest computes it per drop and shows the chosen drop's M (an add with games today and tomorrow, paired with a started drop, reads "1 of 1", not "1 of 2"). Replace computes it for its one drop: `game_totals` and `replace_gains` use the same pair-adjusted days. |
| Replace, a candidate with no eligible game (AT-P1 #1) | In week-priced Replace, a free agent whose only game is today, against a drop whose game has started, has no eligible game for this swap: he is **omitted**, as a free agent with no game that week is today. `add_candidates` takes the drop's started flag. SPEC §7.2 Replace says "a game that week he could play for you". |
| Where the rule is computed | In the service (`suggest.py`), which has the clock: it splits today's slate into the teams whose game hasn't started (today's `playing`) and the teams whose game has (`started`). `horizon` stays pure (it takes `today` as now); the domain stays pure (it takes per-day slot capacities). |
| Per-day slots | A small domain change: `drop_week` / `DropWeek` (and `best_lineup` callers through it) accept a slot capacity per day, so today can have fewer slots than the other days. The existing single-mapping form stays valid. Each day keeps its own mapping and uses it in **all three** solves: the full-roster value, the thresholds, and the exact-tie re-solve in `_with_add` (today `lineup.py:183-184, 220` all use `self._slots`; AT-P1 #2). Splitting the week into two `DropWeek`s in the service was considered (no domain change, no mutmut), and rejected: `rank` and `replace_gains` would each have to add the two gains, concatenate the filled slots and shift day indexes, which is more code in two places than one parameter in one. Test-first, mutmut on `domain/lineup.py`. |
| Gaps | Today's Gaps row is the starting slots the best lineup leaves empty **among those not held by a locked player**: "still open today". |
| Snapshot age | Locked players' slots come from the cached snapshot: normally up to 30 minutes old (the cache TTL). If the owner moved a player after the fetch and before his game started, today's held slot can be wrong in either direction (a slot counted as held that is free, or the reverse). Refresh corrects it. Accepted; noted in DECISIONS. |
| An older snapshot (AT-P1 #4) | After a failed fetch the app keeps serving the last snapshot with `refresh_error` set (`refresh.py:168-173`), which can be from an earlier day; the full snapshot doesn't keep Yahoo's roster date. Both pages **keep estimating** from it, under the existing stale-data notice: Yahoo carries a lineup over from day to day unless the manager changes it, so the last known slot is the best guess the app has, and dropping today would hide the estimate exactly when the owner can't refresh. Recorded in DECISIONS. |
| All of today's games have started | Today stays in `days` (so "This week: Mon-Sun" still reads right) but contributes nothing: every add's today is out and every roster player is locked. No special case. |
| Adds left | Unchanged: an add today uses this week's limit, as Yahoo counts it. |
| Waivers | The page already says available players may be on waivers. Its line gains: "a player on waivers can't play until his claim clears", since today's value assumes he can. |
| Copy | `suggest.html:25`: "(today counts only games that haven't started)" for This week, and for Next week when it includes today. `replace.html:31` week note: unchanged wording ("Week + over {days}"), the days now start today. SPEC §7.2 and DECISIONS: below. |
| SPEC | §7.2 Suggest adds: "the days planned for: from today to the week's end, or next week from the later of its start and today. Today counts only the games that haven't started; a player of mine whose game has started keeps his slot (or his bench spot) for today, and a swap whose drop has started doesn't count today." |
| DECISIONS | A new entry dated 2026-11-30, "A player added today can play today", superseding the 2026-11-27 "Horizon and today" paragraph (that entry is not rewritten). It records the owner's fact, the started rule, the locked-slot rule, the drop assumption, the `None` start time, the snapshot-age error and the per-day slots choice. |

### Worked example

Monday 8:00 pm ET. Starting slots: C 2, LW 2, RW 2, D 4. The 7:00 pm games have started; the 10:00 pm games haven't.

- My C **A** (TTLTST 0.50, 7:00 game) is in a C slot: started, so he holds one C slot today. Today's C capacity is 1.
- My C **B** (0.40, 7:00 game) is on BN: started, so he is out today.
- My C/LW **D** (0.30, 10:00 game) hasn't started: he is in today's list.
- Free agent **X** (C, 0.60, 10:00 game), open roster spot.

Today now: one C slot left, D (0.30) is the only candidate, so D takes it (or LW; same value). With X: X takes the C
slot (0.60) and D moves to LW (0.30). Today's gain: 0.90 - 0.30 = **0.60**, one start. Under the old rule today
would be left out; under a rule that dropped started players without holding their slots, C capacity would look
like 2 and Gaps would show a C hole that doesn't exist.

Same time, free agent **Y** (C, 0.70, 7:00 game): started, so today is not one of his game days.

Same X, but the only drop that fits the cap is **B** (started): by the drop assumption X's today game isn't counted,
so today's gain is 0 for that pair, and X's later days are priced as usual.

## 1. Alternatives

- **A. Today counts, games that haven't started, locked slots held (chosen).** Exact for the data the app has, apart
  from the snapshot's age and the drop assumption.
- **B. Today counts in full, ignoring start times.** Simplest, but in the evening it counts games already over and
  suggests adds that can't play.
- **C. Today counts only games that haven't started, for everyone, no locked slots.** Frees the slots that started
  players hold, so it overstates the gain and shows false gaps once any game has started (the example: C capacity 2).
- **D. Today counts only before the day's first game.** Throws away the late games, which are exactly when the owner
  looks for an add.

## 2. Phases

1. **Domain, test-first** (one commit): per-day slot capacities in `domain/lineup.py` (`DropWeek`, `drop_week`,
   `week_gain`), used in the full value, the thresholds and the tie re-solve. Failing tests first: a day with a
   smaller capacity prices the add against that day's slots only; the mixed-capacity exact tie (AT-P1 #2: one free
   C slot today, two tomorrow, a 0.50 incumbent whose id sorts first keeps today's slot against a 0.50 add, who
   starts tomorrow; assert the gain, Starts and the day index in Fills); the single-mapping form is unchanged; a
   per-day list of the wrong length is a `ValueError`. mutmut on `fha.domain.lineup*`; every non-killed status
   hand-checked (memory: mutmut pitfalls).
2. **Service and pages** (one commit, so every commit's gates pass; AT-P1 #3): `horizon` starts at today (both
   weeks). A pure helper splits today's slate at `now` into playing and started teams. `_days`, `rank`, `_gaps`,
   `replace_gains`, `add_candidates` and `games` take the started teams and today's index (empty when today is not
   in the horizon) and apply the §0 rules: locked players out of today's list and their starting slots held; adds
   with a started game get no today; a started drop removes today from the add's days, and from Starts' M (§0).
   `plan_week` and `_replace_week` pass `clock.now()`. `suggest.html`'s horizon and waivers lines. The existing
   tests that pin the old horizon move with it (the §"Where" table): the expired-week fixtures move past the
   week's actual end, so they still test "No days left this week". New tests, fake clock:
   - before the first game (today counts in full); mid-slate (the worked example, numbers asserted);
   - **the exact boundary** (AT-P1 #5): the demo page with the clock at a scheduled start, where that game is
     excluded and a later one still counts (`nhl/demo.py` starts at 23:00, +30 min, +3 h UTC);
   - all started: the date stays in the horizon, with zero add games, starts and gain for it;
   - today is the week's last day (one day); next week starting today; a `None` start time; a started drop
     (Suggest "1 of 1"; Replace omits a candidate whose only game it removes); a locked bench player;
   - the same pair's rendered Week + and Starts agree on Suggest and Replace.
3. **Docs** (one commit): SPEC §7.2 (Suggest adds and Replace's week chips); the DECISIONS entry; the `suggest.py`
   module and `horizon` docstrings.

Gates on every commit: `uv sync`; `ruff check` and `ruff format --check`; `mypy src scripts`; `pytest --cov` with
`scripts/check_coverage.py`; stdin from `/dev/null` and a time limit on test runs.

## 3. Open questions

None for the owner. For the review: is the drop assumption the right direction, and is the per-day slots change the
smallest correct one?

## 4. Review triage

AT-P1, quality-mgr (Codex gpt-6.2-sol), at `5ea9188`: **ready with changes**, 3 Medium, 2 Low. Each finding
checked against the code at that commit. It also replayed the worked example through the optimizer (+0.60, one
start; 0 against the started drop B) and agreed with the per-day slots choice.

| # | Severity | Finding | Checked | Resolution |
|---|---|---|---|---|
| 1 | Medium | Starts' denominator ignores the drop: Suggest shows `len(add_days)` (`suggest.py:266`), Replace `games(fa, playing)` (`rosters.py:155`); Replace's candidates ignore the drop (`rosters.py:206`). | Confirmed. | **Accepted.** §0 "Starts N of M" and "Replace, a candidate with no eligible game": M is the pair's eligible days on both pages; Replace omits a candidate with none. Tests in phase 2. |
| 2 | Medium | The exact-tie re-solve uses the week's single mapping (`lineup.py:220`), as do the full value and thresholds (`:183-184`). | Confirmed. | **Accepted.** §0 "Per-day slots": the day's mapping in all three; the mixed-capacity tie test in phase 1. |
| 3 | Medium | The horizon change breaks page and service tests that phase 3 would only update later, so phase 2 can't pass its gates. | Confirmed: `test_suggest_page.py:99, 186, 265`, `test_suggest.py:499, 549`. | **Accepted.** Phases 2 and 3 regrouped: the service, the template and every test pinning the old horizon land together; docs in phase 3. The inventory lists those tests. |
| 4 | Low | An older snapshot (after a failed fetch, `refresh.py:168-173`) can be from an earlier day, with no roster date kept. | Confirmed. | **Accepted.** §0 "An older snapshot": keep estimating under the existing stale notice; recorded in DECISIONS. |
| 5 | Low | No test at the exact `start_utc <= now` boundary. | Confirmed: the demo page test's clock (`test_suggest_page.py:399`) is before every demo start. | **Accepted.** Phase 2: a demo page test at a scheduled start; the all-started case asserts the date stays with zero games, starts and gain. |

## 5. Implementation notes

AT-1 (`3fde31a`..`77ec9a4`) and AT-2. Decided while building, confirmed by team-lead:
- A started player in a starting slot holds it whatever his status: Yahoo locks the slot, not the value.
- Today's remaining capacity of a slot type is clamped at 0, so an older snapshot with more players in a type
  than slots can't raise (a 500).
- `today=` and `drop=` are keyword-only with defaults (`NOT_TODAY`, no drop), so existing callers keep their
  meaning.
- The Suggest page's "(today counts only games that haven't started)" comes from a route flag (`has_today`),
  not a `Horizon` field.
- mutmut on `fha.domain.lineup*`: 225 killed, 0 survived, 1 timeout (`_seat` mutant 22, an infinite loop,
  hand-checked). Three equivalent survivors on a length-checked `zip` were removed by indexing instead.
- Suggest's "1 of 1" with a started drop is pinned at rank level (no demo top-10 row pairs a started drop with a
  later-today add); page tests pin that Suggest's Starts equal Replace's for the same pair.
- quality-mgr's implementation review AT-R1 approved `77ec9a4` with 2 nits, both fixed in AT-2.
