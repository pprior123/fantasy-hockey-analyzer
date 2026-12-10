# Plan: smarter match suggestions for league-sheet rows

Status: **approved**, 2026-12-10, after quality-mgr's plan review (SM-P1: ready with changes, 5 findings, all accepted; triage in §4). The owner needs no review of plans.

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
   - **Position, +10 / +4 / -10.** The row's position cell is split into **codes** by a new mapping in the scorer.
     Today's `position_group` behaviour is left unchanged (SM-P1 F5).
     - Codes: `C`, `LW`, `L` → LW, `RW`, `R` → RW, `D`, `G`. Words map too: "Center", "Left Wing", "Right Wing",
       "Defense" / "Defence" / "Defenseman", "Goalie" / "Goaltender".
     - Tokens are split on any non-letter, so `C,LW`, `_LW`, `L/RW` and `LW-RW` all split.
     - Group-only tags (`F`, `W`, "Forward", "Wing") give a group, no codes.
     - Unknown tokens are ignored. A cell with codes in two groups (`C/D`) has a mixed group: no group bonus or
       penalty.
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
4. **"Obviously not on their roster": a stale-row hint** (owner's addendum; SM-P1 F1, F2).
   - A pure `stale_hint(query, others, roster_best_name) -> Outside | None`.
   - **The lookup** is its own exact and normalized name lookup, not `match`, so no fuzzy candidates are scored
     (F4). It finds the players in `others` whose `name_keys` intersect the row's (aliases applied, as in `match`).
     - **The team:** when the row's team is known (canonical), only players with that canonical NHL team count.
       When it is unknown or blank, every name hit counts.
     - **The result:** exactly one hit gives the hint. Zero hits, or two or more, give none, with no position
       tie-break: the hint must be plain.
   - **The gate (F2):** the hint shows only when **no player on the whole roster** has a name score of 90 or more.
     `roster_best_name` is the full roster's maximum name score from `suggest`'s scoring, not the top 3's.
   - **`others` (F2):** built in the service from every other fantasy team's roster, then `snapshot.available`.
     - It excludes every ID on the bound team's roster, and is deduplicated by player ID with roster data first (as
       `LeagueSnapshot.pool` does, `yahoo/models.py:159`).
     - Each entry is `Outside(candidate, owner)`. `owner` is the fantasy team's name, or None for an available
       player. It is kept separate from the candidate's NHL team.
   - **The text:** "Looks like **Bob Smith** (TOR), on **Team X**: a stale row", or "…, available in Yahoo: a stale
     row". "Available", not "free agent": the pool includes waivers. The 3 roster suggestions and the chooser are
     still listed below.
   - It is a display hint only: never a binding, never a confirm button (the confirm endpoint accepts roster players
     only).
5. **Admin review** (`admin.html` discrepancies section; SM-P1 F3):
   - **Which rows.** Suggestions, the hint and the chooser appear only for **review-eligible rows**: unmatched rows
     with a name that are counted, or inside the IR block (`in_ir_block`). This is the writer's filter
     (`services/sheet_update.py:141`).
     - A nameless salary or buyout line gets none.
     - An IR-labelled row outside the block isn't listed at all: it may be a contact line.
     - One helper, `review_rows(report)`, decides this for both the page and the confirm endpoint. The endpoint
       refuses a key that isn't review-eligible, and still accepts any player on the roster for an eligible row.
   - **What shows** for each eligible row:
     - up to 3 suggestion buttons, each "Name · Pos · reasons";
     - the hint line when present;
     - a **Choose from roster** form: a `<select>` of every player on the roster, sorted by name, each "Name · Pos ·
       Team", with "(on row N)" for matched ones. It posts to the same confirm endpoint, which already checks the
       player is on the roster. A native select type-aheads on a phone.

     All values are rendered through autoescaped interpolation.
6. **Where it runs: Admin only (SM-P1 F4).** `match_tab`, `tab_reports`, their signatures and their two
   non-Admin callers (`league_view.py:302`, `services/sheet_update.py:92`) are unchanged. Page loads and the sheet
   writer's pre-check, plan and read-back pay nothing.
   - The Admin route decorates its existing reports: for each review-eligible row it calls `suggest` with that
     tab's roster and the **taken** map, built from the surviving post-collision matches (`RowMatch.player_id`),
     then `stale_hint`.
   - The result goes in an Admin-only view model (`ReviewRow(match, suggestions, hint)`); `RowMatch` itself is
     untouched.
   - Nothing is persisted: the writer's statuses, `how` and the stored bindings stay as they are. A test pins that
     rendering Admin changes no binding.

### Worked example

Tab "Team X", row 14: `J. Smith`, `LW`, `TOR`. The roster includes:
- John Smith (LW, TOR), missing from the tab;
- Jake Smyth (C, BOS), missing from the tab;
- Joel Smith (D, TOR), on row 9.

| Player | Name | Position | Team | Other | Total | Reasons |
|---|---|---|---|---|---|---|
| John Smith | 90 (initial + surname) | +10 | +10 | | **110** | `LW ✓ · TOR ✓ · name 90` |
| Joel Smith | 90 | -10 | +10 | -20 | **70** | `pos ✗ · TOR ✓ · name 90 · on row 9` |
| Jake Smyth | 66.67 (token_sort; the surnames' `fuzz.ratio` is 80, below 85, so no initial + surname) | +4 | 0 | | **70.67** | `F · team ≠ · name 67` |

These are rapidfuzz 3.14.6 figures from quality-mgr's SM-P1 check: today's `_score` gives John and Joel 83.33 and
Jake 66.67. Today's rank by name alone puts John and Joel level, with the order decided by name. The new order is
**John, Jake, Joel**. The exact numbers are pinned in tests.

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

- An Admin-side helper (in `services/league_sheet.py` or a small `services/match_review.py`):
  - `review_rows(report)` (§0.5);
  - building `others` (§0.4: excluding the bound roster, deduplicated, roster first);
  - the `ReviewRow` decoration (§0.6).

  `tab_reports` and `match_tab` are unchanged.
- `routes/admin.py`: decorate the reports for the page; the confirm endpoint refuses a key that isn't
  review-eligible.
- `admin.html`: the buttons with reasons, the hint, and the Choose from roster form, for eligible rows only.
- Tests:
  - suggestions come after the collision check (taken rows marked from the post-collision matches);
  - the hint:
    - for a row naming another team's player;
    - an available player ("available in Yahoo");
    - a known-team mismatch gives no hint;
    - two outside hits give no hint;
    - a strong roster name outside the top 3 suppresses it;
    - an outside player listed twice gives one hit;
  - Admin:
    - a buyout line and an IR-labelled row below the block get no controls, and the out-of-block row's text isn't
      rendered;
    - rendering Admin changes no binding and no writer status;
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

SM-P1 (quality-mgr, 2026-12-10, at `48c680f`): **ready with changes**, 5 findings (4 Medium, 1 Low). team-lead
checked each one against the code. Report: `fha-team/docs/reports/SM-P1-quality-mgr.md`; the log is on PR #37.

| # | Severity | Finding | Checked | Resolution |
|---|---|---|---|---|
| F1 | Medium | A pool MATCHED can contradict the row's known NHL team (`matcher.py:201, 213`), and a position tie-break also matches (:228); too weak for "stale row". | Confirmed: `plausible` only rejects when both team and group contradict. | **Accepted.** §0.4: the hint uses its own exact or normalized lookup: same canonical team required when known, exactly one hit, no position tie-break. |
| F2 | Medium | The gate must use the whole roster's best name, not the top 3; `others` must exclude the bound roster and be deduplicated (a repeat gives false ambiguity). | Confirmed: `suggest` returns 3 by total; `match` gives AMBIGUOUS on repeats (:230). | **Accepted.** §0.4: `roster_best_name` over the full roster; `others` excludes the roster and is deduplicated, roster first; `owner` kept separate; "available in Yahoo". |
| F3 | Medium | Review controls must be limited to named rows in the counted range or IR block (a buyout line or an out-of-block IR row may be a contact line). | Confirmed: `admin.html:139-141` lists every unbound row, with "(no name)". | **Accepted.** §0.5: `review_rows`, shared by the page and the confirm endpoint; tests for a buyout line and an out-of-block row. |
| F4 | Medium | Run the ranking and the outside lookup only for Admin; `tab_reports` runs on page loads and in the writer. | Confirmed: callers at `league_view.py:302` and `services/sheet_update.py:92`; `match` scores every candidate on a miss (:232-235). | **Accepted.** §0.6: Admin-only decoration, `tab_reports` unchanged, and the hint avoids `match`. |
| F5 | Low | The worked numbers are wrong (Jake 70.67 edges Joel 70), and the position split needs precise codes. | Accepted on quality-mgr's rapidfuzz run; `position_group` gives groups only (`names.py:252`). | **Accepted.** The worked example is corrected (John, Jake, Joel); §0.3 gives the code mapping, with `position_group` unchanged. |

SM-R1 (quality-mgr, 2026-12-10, at `00d41ea`): **changes needed**, 6 findings (4 Medium, 2 Low). team-lead checked
each one against the code and accepted all six; the fix round is SM-3. Report:
`fha-team/docs/reports/SM-R1-quality-mgr.md`; the log is on PR #37.

| # | Severity | Finding | Checked | Resolution (SM-3) |
|---|---|---|---|---|
| F1 | Medium | An out-of-block row's team cell shows under "Unknown NHL teams" (`league_sheet.py:284`, `admin.html:137`). | Confirmed: `unknown_teams` reads every row. | **Accepted.** Admin lists unknown teams from counted and in-block rows only (`match_review.unknown_teams`); tests with synthetic NAME and TEAM markers. The parser and stored sheet keeping the hidden row's fields predates this PR: tracked separately. |
| F2 | Medium | The chooser submits a player the owner never picked (`admin.html:163-165`). | Confirmed. | **Accepted.** An empty, selected, `required` placeholder; an empty post binds nothing. |
| F3 | Medium | A key shared with another row reports success but stays unresolved (`routes/admin.py:456-458`, `league_sheet.py:295-314`). | Confirmed: a shared key binds both rows, then the collision check contests both. | **Accepted.** The confirm refuses a key held by more than one row, naming the rows by number; `match_tab` unchanged. |
| F4 | Medium | `docs/DECISIONS.md` conflicts with `main`. | Confirmed. | **Accepted.** `main` merged, both 2026-12-10 entries kept, gates on the merge. |
| F5 | Low | `J-Smith` / `J_Smith` miss the initial + surname score (`match_suggest.py:131-136`). | Confirmed. | **Accepted.** The text after the initial is compared to the player's normalized surname; mutmut rerun. |
| F6 | Low | "needs a look" with nothing listed (a hidden row only). | Confirmed. | **Accepted.** A row-number-only badge for a hidden row; the shared aggregate for other pages unchanged. |

## 5. Implementation notes

**SM-1** (`f705230`, the domain):
- `suggest` returns `Suggestions(top, best_name)`: the top 3 and the whole roster's best name score, which the
  service passes to `stale_hint` as `roster_best_name`. `taken` maps a player ID to a sequence of rows.
- `matcher._score` became `matcher.name_score` (public); this plan's `_score` means it.
- A player's codes come from his Yahoo eligible positions first, his display position when those are empty.
  `Candidate.eligible` is filled only by `free_agents.candidates`.
- A mixed cell (`C/D`) has no group term but still scores +10 on a shared code.
- Several taken rows read "on rows 9, 14", with one penalty. The overlap reason joins codes: "C/RW ✓".
- `stale_hint` itself deduplicates its hits by player ID.

**SM-2** (the service, Admin, the docs):
- `services/match_review.py` holds `review_rows`, `listed_rows` (the unbound rows the page lists: counted or in
  the IR block, named or not), `taken_rows`, `outside` and `review_tab` (`TabReview(reviews by row number,
  chooser)`). It builds `others` once per tab, on the first review row.
- Review rows include every unbound named row in range, whatever the cascade's status (review, unmatched,
  ambiguous), as Admin listed them before. The writer's own review list (`sheet_update`) still takes review and
  ambiguous rows only; it is unchanged.
- The confirm endpoint's new refusal reads "that row isn't up for review"; it covers a bound row too.
- The hint shows the canonical NHL code ("TOR"), as the reasons do; the chooser too, falling back to Yahoo's
  string when unmapped.
- `position_codes` now matches "left wing(er)" / "right wing(er)" as whole words (SM-1 replaced substrings, so
  "Left Winger" became `lwer` and read nothing). mutmut on `fha.domain.match_suggest*`: 203 of 203
  killed.

**SM-3** (the SM-R1 fix round):
- `main` is merged first, as its own commit; DECISIONS keeps Net starts, then Smarter match suggestions.
- `match_review.shared_key(report, key)`: the refusal when two or more of the tab's rows (listed or not) hold the
  key, e.g. "rows 9 and 22 read the same (name and position); change one in the sheet". The confirm endpoint
  raises it after the review-row check; `ReviewRow.shared` carries it, and Admin shows "Can't match it here: …"
  in place of the row's hint, suggestions and chooser.
- The chooser starts with `<option value="" selected>Pick a player</option>` and is `required`. An empty
  `player_id` is a missing form field: the 400 page, nothing bound.
- `match_review.unknown_teams(report)` reads only listed rows; `TabReport.unknown_teams` is unchanged and
  `admin.html` is its only renderer (the CSV import's "Unknown teams" is the free-agent report's own list).
- `match_review.hidden_note(report)`: when nothing visible differs (no roster player missing, no listed row,
  payroll and cap equal) and unlisted rows are unbound, the badge reads "Row 31, outside the IR block, isn't
  matched (not shown)" ("Rows 31 and 33, …, aren't …" for several). "Outside", not "below": with no IR block,
  every uncounted row is unlisted.
- `_initial_surname` compares `rest` to the player's surname, so `J-Smith` and `J_Smith` score 90.
