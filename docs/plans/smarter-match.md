# Plan: smarter match suggestions for league-sheet rows

Status: **draft**, 2026-12-10, waiting for quality-mgr's plan review (SM-P1). The owner needs no review of plans.

## The request

The owner (2026-12-10, relayed by the operator, `fha-team/docs/relay-2026-12-10-smarter-match.md`): "there are
ALWAYS issues finding players on their teams probably because they don't spell the names correctly … it has often
been clear what player I should bind to but your suggestions don't include it. You can match by team, position,
salary, and fuzzy name match and then produce a score that way, right?"

He won't message managers (no audit screen) and wants no AI.

Codex pre-reviewed the operator's proposal (`fha-team/docs/reports/SM-P0-codex.md`, "sound with changes"). The
operator accepted its design.

Then the owner added: "from roster should be the default that it chooses the top 3 from, unless it is obviously not a
player from their roster".

## What the code does now (verified 2026-12-10)

- A league-sheet row is matched only against its bound team's Yahoo roster (`Scope.ROSTER`), through the cascade:
  exact name + team, normalized name + team, normalized name, surname in roster (`domain/matcher.py:170-230`).
- When the cascade finds nothing, the **top 3 are ranked by name score alone**:
  `(-s.score, _other_group(...), *_order(...))[:TOP]` with `_score` = `fuzz.token_sort_ratio` over name keys
  (`matcher.py:232-238, 266-284`).
  - Position group only breaks equal name scores, and the NHL team never counts. So a messy name ("J. Smith", a
    typo) can push the right player out of the 3.
  - The 75 bar (`ROSTER_FUZZY`) only sets REVIEW versus UNMATCHED. Both carry the candidates, and Admin shows them
    (`admin.html:139`).
- A row whose bound player is still on the roster keeps him. Two rows on one player both go to review
  (`services/league_sheet.py:290-316`).
- Admin's review offers the candidates as buttons, which post to `/admin/sheet/confirm`. That endpoint accepts **any
  player on the tab's Yahoo roster** (`routes/admin.py:430-445`).
- Yahoo has no salary for a player. The sheet salary map is built from the matches, so a salary signal would be
  circular (SM-P0 item 2).

## 0. Decisions

1. **Suggestions only; never an automatic binding.** Statuses, the cascade, the writer's statuses (`matched` /
   `unmatched` / `review`) and free-agent (PuckPedia) matching are unchanged. A wrong automatic binding silently moves
   a salary (DECISIONS, M3; SM-P0 item 4).
2. **The top 3 always come from the tab's Yahoo roster** (owner's addendum). A new pure ranker,
   `domain/match_suggest.py` `suggest(query, roster, taken, aliases) -> tuple[Suggestion, ...]`, scores every
   roster player and returns the best 3 with reasons. It runs in the service **after** the whole-tab collision check
   (`taken` = player ID → the rows matched to him), so sheet order can't decide who is free.
3. **The score**, in points:
   - **Name, 0–100, the main evidence.** The best of:
     - today's `_score` (token_sort_ratio over the normalized name keys, nicknames, accents folded, plus the surname
       in roster scope);
     - **initial + surname:** a row whose first name is one letter ("J. Smith", "Smith, J.", "J Smith") scores 90
       against a player with that initial whose surname matches. A surname "matches" at `fuzz.ratio >= 85` on the
       normalized surnames, so small typos still count.
   - **Position, +10 / +4 / -10.** The row's position cell is split into codes (C, LW, RW, D, G).
     - Overlap with the player's Yahoo **eligible positions** gives +10, reason `LW ✓`.
     - The same F/D/G group only gives +4.
     - A contradicting group (both known, different) gives -10, reason `pos ✗`.
     - A blank or unreadable cell gives 0.
   - **NHL team, +10 / 0.** Canonical teams equal gives +10, reason `TOR ✓`. A different known team gives 0 with the
     reason `team ≠` (an NHL trade is common, so there's no penalty). Unknown gives 0.
   - **Already matched, -20.** A player matched to another row is still listed (a duplicate is possible), with the
     reason `on row 12`. A player missing from the tab gets no penalty, so he ranks above equals.
   - **No salary signal** (§1).

   The rank is the total descending, then the name score, then name and ID (stable). Reasons read in order, e.g.
   `LW ✓ · TOR ✓ · name 68` or `pos ✗ · team ≠ · name 81 · on row 12`. Weights and bars are constants in the
   module, recorded in DECISIONS.
4. **"Obviously not on their roster": a stale-row hint** (owner's addendum).
   - A second pure function, `stale_hint(query, others, aliases) -> Candidate | None`. It runs today's cascade
     (`match`, `Scope.POOL`, so no surname step) over the league's other players: every other fantasy team's roster
     and the snapshot's available players (`LeagueSnapshot.available`). It returns the player only on
     `Status.MATCHED` (a unique exact or normalized name, team-checked where the row has a team).
   - It is shown only when **no roster suggestion has a name score of 90 or more**. A near-exact roster name always
     wins.
   - The review then leads with: "Looks like **Bob Smith**, now on **Team X** (or: a free agent): a stale row". The
     3 roster suggestions and the chooser are still listed below.
   - It is a display hint only: never a binding, never a confirm button (the confirm endpoint accepts roster players
     only).
5. **Admin review** (`admin.html` discrepancies section):
   - up to 3 suggestion buttons, each "Name · Pos · reasons";
   - the hint line when present;
   - a **Choose from roster** form: a `<select>` of every roster player, sorted by name, each "Name · Pos · Team",
     with "(on row N)" for matched ones. It posts to the same confirm endpoint, which already checks roster
     membership. A native select type-aheads on a phone.
6. **Where it runs.** `match_tab` keeps the cascade per row. A second pass after the collision check fills
   `RowMatch.suggestions` and `RowMatch.hint` for every row without a player. `tab_reports` gains an `others`
   argument, supplied by its two callers (`league_view.py:302`, `services/sheet_update.py:92`) from the snapshot.
   - On the owner's own tab, the writer's statuses don't change (§0.1), so `plan_update` is unaffected.
   - The sheet update page doesn't render suggestions; review stays on Admin.

### Worked example

Tab "Team X", row 14: `J. Smith`, `LW`, `TOR`. The roster includes:
- John Smith (LW, TOR), missing from the tab;
- Jake Smyth (C, BOS), missing from the tab;
- Joel Smith (D, TOR), on row 9.

| Player | Name | Position | Team | Other | Total | Reasons |
|---|---|---|---|---|---|---|
| John Smith | 90 (initial + surname) | +10 | +10 | | **110** | `LW ✓ · TOR ✓ · name 90` |
| Joel Smith | 90 | -10 | +10 | -20 | **70** | `pos ✗ · TOR ✓ · name 90 · on row 9` |
| Jake Smyth | token_sort only, about 60: the surnames' `fuzz.ratio` is 80, below 85, so no initial + surname | +4 | 0 | | about 64 | `F · team ≠ · name ~60` |

Today's rank by name alone would put Joel and John level, with the order decided by name. The new rank puts John
first. The exact numbers are pinned in tests.

## 1. Alternatives

- **Automatic binding above a high bar and margin** (the relay's "optional auto-bind"). Rejected per SM-P0 item 4
  and SPEC §6 (fuzzy matches need confirmation). It would save one tap and risk a silent wrong salary.
- **A salary signal.** Rejected for now: Yahoo has no AAV, and the sheet map is built after matching. A PuckPedia or
  manual AAV could become a small tie-breaker later.
- **Changing the cascade or the REVIEW/UNMATCHED bar.** Rejected: the problem is which candidates are shown, not
  which rows bind. Status changes would reach the sheet writer.
- **AI ranking.** Rejected by the owner.
- **A search box with a JS filter** instead of a `<select>`. Rejected: a native select is searchable on a phone and
  needs no script.

## 2. Phases

One task per phase, one commit each, a fresh developer session each, every phase green.

### Phase 1 (SM-1): the domain. Test first.

`src/fha/domain/match_suggest.py`, pure:
- `Suggestion(candidate, total, name_score, reasons: tuple[str, ...])`;
- `suggest(...)`, `stale_hint(...)` and the initial + surname scorer;
- position-code splitting. Reuse `names.py` helpers (`normalize_name`, `name_keys`, `surname`, `position_group`,
  `canonical_team`). If a helper is missing, add it there with its own tests.

`Candidate` gains `eligible: tuple[str, ...] = ()`, filled by `free_agents.candidates` from
`Player.eligible_positions`. That change, and its test, belong to this phase.

Tests:
- the worked example;
- each reason and weight;
- "Smith, J." and "J Smith";
- accents and nicknames (through `_score`);
- a taken player still listed but lower;
- stable order on ties;
- the hint: unique exact or normalized only, none on ambiguity, none when a roster name scores 90 or more.

Hypothesis property: the result is the top 3 of the full ranking and doesn't depend on the input order.

mutmut on `fha.domain.match_suggest*` (and `names` if touched). Treat every status other than `killed` as a
survivor and hand-check it.

### Phase 2 (SM-2): the service, Admin and the docs

- `services/league_sheet.py`: the second pass, `RowMatch.suggestions` / `hint`, and `tab_reports(..., others)`.
  Both callers pass the other teams' players and `snapshot.available`.
- `admin.html`: the buttons with reasons, the hint, and the Choose from roster form.
- Tests:
  - the service fills suggestions after the collision check (taken rows marked);
  - the hint for a row naming another team's player;
  - the Admin page renders the reasons and the chooser;
  - confirming a chooser pick binds it;
  - a non-roster ID is still refused.
- Docs:
  - SPEC §6: suggestions and the score, the hint, and the chooser;
  - DECISIONS: a new entry "2026-12-10 — Smarter match suggestions", with the weights and bars, no auto-binding,
    no salary signal, and the alternatives;
  - this plan's notes.

Gates in every phase, run by developer before the commit. Quiet output: log to a file and print the summary and
failures only.

```
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy src scripts
uv run pytest --cov --cov-report=json < /dev/null && uv run python scripts/check_coverage.py
```

## 3. Open questions

None for the owner. The weights are a first setting; if the owner reports a miss, team-lead tunes them with a
test case.

## 4. Review triage

(SM-P1, to come.)

## 5. Implementation notes

(To come.)
