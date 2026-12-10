# Plan: show the net change in my team's starts for a swap

Status: **draft**, 2026-12-10, waiting for quality-mgr's plan review (NS-P1). The owner needs no review of plans.

## The request

The owner (2026-12-10, relayed by the operator): "does the player add recommender we just added take into account
that when we drop a player he would not be a part of our roster anymore for the week? (when we replace a player it
says something like "2 of 2", I want to see "net increase in games played by my team")"

**The answer to his question is yes for Week +, no for Starts.**
- **Week +** already nets the swap out. It is `Σ over the days [best lineup with the swap - best lineup now]`
  (`src/fha/domain/lineup.py:200-220`, `week_gain` at :248; `src/fha/services/suggest.py:19-21`). "Best lineup now"
  holds the drop, and "with the swap" doesn't, so the drop's lost starts and anyone the add benches are subtracted.
- **Starts ("2 of 2")** is the add's own starts out of his games (`suggest.html:61`, `replace.html:53`). It counts
  neither the drop's lost starts nor anyone the add benches.

## 0. Decisions

1. **Net starts**, per swap, means `Σ over the horizon's days [starts(best lineup with the swap) - starts(best
   lineup now)]`. It comes from the same solves that price Week +, over the same days and per-day slots, with the
   same today rules.
   - The sum covers **every** horizon day, including days the add has no game. The drop's lost starts are on those
     days.
   - With values >= 0, the best lineup also has the most starts possible (`lineup.py` module docstring: a largest
     independent set). So net starts is the change in how many C/LW/RW/D starts the team can fill: the owner's "net
     increase in games played by my team". It doesn't depend on TTLTST.
   - It counts skater starts only. Goalies aren't in the lineup model.
2. **It replaces "N of M"** on both Suggest adds and Replace, in a column headed **Net starts**. The owner's ask reads
   as "replace", and the Suggest table already has 9 columns on a phone.
   - **Suggest** keeps **Fills** ("Sat C, Mon D"), which still lists the add's own starts. The page note says why
     Fills can list two days beside a net of 0.
   - **Replace** has no Fills column, so after this change the add's own start count isn't shown there. This is
     accepted. Net starts is the number the owner asked for, and Week + already reflects the add's starts.
3. **Cell text:** `+2`, `0`, `-1` (ASCII minus, like `signed`). There is no plus sign on zero; `signed(0, 0)` prints
   `+0`, so it isn't reused. A new filter, `net_starts(n: int) -> str`, prints `f"{n:+d}" if n else "0"`. The cell
   gets `good` only when the value is above 0. A Replace row whose swap can't be priced keeps its dash, as now.
4. **Ranking is unchanged: by Week +**, then the add's TTLTST.
   - Week + weighs each start by TTLTST. Ranking by net starts would put a weak player with more games above a
     strong one with fewer.
   - Net starts is shown beside Week +, not used to sort. A positive Week + with a negative net (a better player
     who plays fewer games than the drop) is a real trade-off that the owner can now see.
   - The best-drop choice per add is unchanged: the highest Week +.
5. **Code that goes dead is deleted:**
   - `Suggestion.starts` and `Suggestion.games`, plus the `n_games` slot in `_Best`;
   - `suggest.games()`;
   - `game_totals` and its computation in `routes/rosters.py` (:155-160, :189).

   `_pair_days` and `add_candidates` stay. They still decide which days an add can play with a started drop, and
   which free agents Replace lists.
6. **Unchanged limits:**
   - Suggest still hides gains under 0.005 (`MIN_GAIN`). An add who would only fill an empty slot at TTLTST 0
     (unrated) adds starts but isn't suggested, as now.
   - Net starts uses the snapshot's lineup the same way Week + does. The snapshot-age and started-drop assumptions
     (DECISIONS 2026-11-30) apply to it unchanged.

### Worked examples (one D slot type, values are TTLTST)

**A. "2 of 2" but a net of 0.** Slots `{D: 2}`, days Mon and Tue.
- Roster: A (D, 0.6), B (D, 0.4) and the drop c (D, 0.3), all three playing both days.
- Best lineup now: A and B each day, so 2 starts a day, value 1.0.
- Add x (D, 0.5), playing both days. With the swap: A and x start, and B is benched.
- Week + = (1.1 - 1.0) x 2 = **+0.20**. Old Starts: **2 of 2**. Net starts: (2 - 2) x 2 = **0**.

**B. A positive Week + and a negative net.** Slots `{D: 2}`, days Mon, Tue and Wed.
- Roster: A (D, 0.6) and the drop c (D, 0.1), both playing all three days.
- Best lineup now: 2 starts a day, value 0.7 a day, so 2.1 and 6 starts over the three days.
- Add x (D, 0.5), playing Mon only. With the swap: Mon is A and x (1.1, 2 starts), Tue and Wed are A alone (0.6 and
  1 start each), so 2.3 and 4 starts.
- Week + = **+0.20**. Old Starts: **1 of 1**. Net starts: **-2**.

**C. An open spot.** No drop, so nobody loses starts. If x benches nobody, net starts = x's starts. If x takes a
starter's slot, the benched starter's start is lost, so the net is smaller.

## 1. Alternatives

- **Show both "N of M" and the net.** Rejected: there's no room on a phone, and the owner asked for the net instead.
  Suggest's Fills still lists the add's own days.
- **Rank by net starts, or by net starts then Week +.** Rejected for the reason in decision 4.
- **Compute the net in the service with separate `best_lineup` calls.** Rejected: that is a second solve per day, per
  swap. `DropWeek` already has each day's best (value, starts) with and without the add, and the starts are thrown
  away today.

## 2. Phases

Each phase is one task, one commit and one fresh developer session. Each one builds and passes the gates.

### Phase 1 (task NS-1): the domain: `SwapGain.net_starts`. Test first.

`src/fha/domain/lineup.py`:
- `SwapGain` gains `net_starts: int` as its last field (no default). Its comment: "the team's starts with the swap
  minus without it, summed over every day".
- `_Day.full` becomes the day's best `(value, starts)` with the whole roster.
- `_with_add` returns `(slot, (value, starts))`. In the exact-tie branch it uses the direct solve's
  `(lineup.value, lineup.starts)`.
- `DropWeek.gain` sums `after[1] - full[1]` over every day, as it sums the value.
- Module docstring: one line on net starts.

Tests (`tests/unit/test_lineup.py`), written first and failing:
- `oracle` also returns `Σ over all days [after.starts - best_lineup(day).starts]`, and `check_against_oracle`
  asserts `result.net_starts` equals it. The existing hypothesis properties then cover it.
- Worked examples A and B as named unit tests, plus an open-spot case (C).
- A case where the add has no game on a day the drop plays: the net counts that day.

Existing positional `SwapGain(...)` constructions in `tests/unit/services/test_suggest.py` (:675, :683) get the new
field. This is the only change outside `test_lineup.py` in this phase.

mutmut on `fha.domain.lineup*` (`rm -rf mutants` first). Every status other than `killed` is a survivor: hand-check
it (memory file `mutmut-pitfalls.md`), then kill it or justify it in the report.

### Phase 2 (task NS-2): Suggest, Replace and the docs

- `src/fha/services/suggest.py`:
  - `Suggestion` loses `starts` and `games` and gains `net_starts: int`.
  - `_Best` loses `n_games`.
  - `rank` fills `net_starts` from the best drop's `SwapGain`.
  - `games()` is deleted.
  - The module docstring says what net starts means.
- `src/fha/web/routes/rosters.py`: `game_totals` and the `games` import are removed. Replace's template reads
  `gains[fa].net_starts`.
- `src/fha/web/format.py`: the `net_starts` filter, registered beside `week_plus`.
- `suggest.html`:
  - The Starts header becomes **Net starts**, and the cell becomes `s.net_starts|net_starts`, with `good` above 0.
  - The muted note (:18) adds: "Net starts is your team's starts that week with the swap minus without it: the
    add's starts, less the drop's and anyone he benches. Fills lists the add's own starts."
- `replace.html`:
  - The header becomes **Net starts**, and the cell becomes `g.net_starts|net_starts` (dash when there's no `g`).
  - The week note (:39) adds the same sentence, without the Fills part.
- Tests:
  - `tests/unit/services/test_suggest.py`: the `games()` assertions go. The "Starts' M" test (:686-697) is
    rewritten to pin `net_starts` with a started drop. One `rank` test pins worked example B: the row is listed,
    with a positive gain and `net_starts == -2`.
  - `tests/unit/web/test_suggest_page.py`: the header (:265), the cell text for `+N`, `0` and `-N`, the dash on an
    unpriced Replace row (:357), the column comments (:268, :555) and the M test (:504) are updated to the net.
  - A `format` test pins `net_starts` for -1, 0 and 2.
- Docs:
  - SPEC §7.2 (:666-670 Replace, :691-694 Suggest): "Starts ("3 of 4") ..." becomes the net starts definition. The
    Replace text says the column is Net starts.
  - DECISIONS: a new dated entry "2026-12-10 — Net starts replaces N of M". It records the definition, the
    replace-not-beside choice, ranking kept by Week +, the cell text, what was deleted, and the alternatives.
    The 2026-11-30 entry's line "Starts' M (on both pages) leaves it out" stays as history, and the new entry
    says that it no longer applies.
  - This plan's status becomes implemented, with notes in §5.

Gates in both phases (developer, before the commit; quiet output: log to a file, print the summary and failures
only):

```
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy src scripts
uv run pytest --cov --cov-report=json < /dev/null && uv run python scripts/check_coverage.py
```

## 3. Open questions

None for the owner. If the review finds a reason to show both numbers, team-lead decides, and the decision is
recorded here and in DECISIONS.

## 4. Review triage

(NS-P1, to come.)

## 5. Implementation notes

(To come.)
