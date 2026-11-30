# Plan: a player added today can play today

Status: **draft**, 2026-11-30, for quality-mgr's plan review (AT-P1). The owner needs no review of plans.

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
| `tests/unit/web/test_suggest_page.py` | Page tests that pin the horizon text and days. |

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
| Where the rule is computed | In the service (`suggest.py`), which has the clock: it splits today's slate into the teams whose game hasn't started (today's `playing`) and the teams whose game has (`started`). `horizon` stays pure (it takes `today` as now); the domain stays pure (it takes per-day slot capacities). |
| Per-day slots | A small domain change: `drop_week` / `DropWeek` (and `best_lineup` callers through it) accept a slot capacity per day, so today can have fewer slots than the other days. The existing single-mapping form stays valid. Splitting the week into two `DropWeek`s in the service was considered (no domain change, no mutmut), and rejected: `rank` and `replace_gains` would each have to add the two gains, concatenate the filled slots and shift day indexes, which is more code in two places than one parameter in one. Test-first, mutmut on `domain/lineup.py`. |
| Gaps | Today's Gaps row is the starting slots the best lineup leaves empty **among those not held by a locked player**: "still open today". |
| Snapshot age | Locked players' slots come from the cached snapshot (up to 30 minutes old). If the owner moved a player after the fetch and before his game started, today's held slot can be wrong in either direction (a slot counted as held that is free, or the reverse). Refresh corrects it. Accepted; noted in DECISIONS. |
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
   `week_gain`). Failing tests first: a day with a smaller capacity prices the add against that day's slots only;
   the single-mapping form is unchanged; a per-day list of the wrong length is a `ValueError`. mutmut on
   `fha.domain.lineup*`; every non-killed status hand-checked (memory: mutmut pitfalls).
2. **Service** (one commit): `horizon` starts at today (both weeks). A pure helper splits today's slate at `now`
   into playing and started teams. `_days`, `rank`, `_gaps`, `replace_gains`, `add_candidates` and `games` take the
   started teams and today's index (empty when today is not in the horizon) and apply the §0 rules: locked players
   out of today's list and their starting slots held; adds with a started game get no today; a started drop
   removes today from the add's days. `plan_week` and `_replace_week` pass `clock.now()`. Tests with a fake clock:
   before the first game (today counts in full), mid-slate (the worked example, numbers asserted), all started
   (today adds nothing, the page still renders), today is the week's last day (one day), next week starting today,
   a `None` start time, a started drop, a locked bench player, and Gm / Starts agreeing with Week +.
3. **Pages and docs** (one commit): `suggest.html` horizon and waivers lines; the existing page tests updated;
   SPEC §7.2; DECISIONS entry; the `suggest.py` module and `horizon` docstrings.

Gates on every commit: `uv sync`; `ruff check` and `ruff format --check`; `mypy src scripts`; `pytest --cov` with
`scripts/check_coverage.py`; stdin from `/dev/null` and a time limit on test runs.

## 3. Open questions

None for the owner. For the review: is the drop assumption the right direction, and is the per-day slots change the
smallest correct one?

## 4. Review triage

(AT-P1, to come.)
