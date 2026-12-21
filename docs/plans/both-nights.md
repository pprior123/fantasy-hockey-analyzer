# Plan: Players "Tonight + tomorrow" means both nights

Status: **approved**, 2026-12-21, after quality-mgr's plan review (BN-P1: ready with changes, 4 findings, all
accepted; triage in §6). The owner needs no review of plans (2026-11-27); team-lead decides the details below.

The owner's request (2026-12-21, relayed by the operator, `fha-team/docs/relay-2026-12-21-both-nights.md`): "when I
choose 'Today and tomorrow' in the players window, it seems like it is showing players that play 'today OR
tomorrow' but I really want the AND." Confirmed with the owner: change the **Players** chip only; **leave the
Rosters chip as it is** (it filters nobody; it counts games per player and for the lineup).

It narrows PR #31's filter (`docs/plans/tonight-tomorrow.md`, DECISIONS "2026-11-27 — Tonight + tomorrow"). No
domain code changes, so no mutmut run.

## 0. Decisions

| Question | Decision | Why |
|---|---|---|
| The filter | With `tonight=2`, Players keeps a player only when his NHL team has a game tonight **and** on the next Eastern date. `tonight=1` is unchanged. | The owner's request. |
| The label | Keep **Tonight + tomorrow**. | The owner already reads it as both nights (his complaint is the behaviour, not the word). Rosters keeps the same label for the same two days; a Players-only rename would split them and break ~20 test assertions for no gain. |
| Gm column | Keep it. While the filter applies every listed count is 2, as every count is 1 under Tonight. | Zero code; a steady layout across the chips; it still shows the dash on the unfiltered list when a day is unavailable. Dropping it touches `show_games`, `colspan`, the rows partial and tests to remove one column. |
| A day unavailable | Unchanged: filter only when both days' slates are available (fresh or stale); otherwise the normal list, the chip unlit and a note naming the missing day. Never fall back to one day or to OR. | Filtering on tonight alone would list players who may not play tomorrow, the reverse of what was asked. The old reason ("would hide players who play only on the missing day") was OR-specific; DECISIONS restates it for AND. |
| An off day | Still counts as available, so an off day on either date empties the list with the chip lit: "No players match." plus the existing "No games tonight." / "No games Sat." note. | It is the true answer. The NHL's Christmas break (no games 24–26 Dec) makes this likely within days. |
| Both days have games but no team plays both | Add one note, **"No team plays tonight and Sat."** (tomorrow's weekday), so the empty list explains itself. Shown only with `tonight=2`, both slates available, both with games, and no team in both. | Most nights only a few teams play back-to-back, and some nights none do; "No players match." alone would look like a bug. Players only: Rosters doesn't filter. |

## 1. What changes

- `src/fha/web/routes/players.py:142-147`: `playing` becomes the **intersection** of the slates' team sets, not
  the union. With one slate it is the same set, so Tonight is untouched. `zero_gp_hidden` and the Show more
  partial already take the same `playing`, so they follow.
- **The two-day fingerprint changes** (BN-P1 F1): `slate_fingerprint` (`players.py:82-93`) hashes only the game
  labels, so a phone tab opened before the deploy would page the both-nights list under its either-day rows with no
  reload prompt. Add a filter revision to the **two-day** hash only (e.g. `_labels_hash(["both", [labels...]])`);
  the one-day fingerprint stays as pinned. Test: a Show more link carrying the old two-day fingerprint (the current
  formula, computed in the test) gets the existing reload response, not rows.
  Update the comment at :142 and `players_table.py:67` ("0 off, 1 tonight, 2 tonight and tomorrow (both)").
- The new note (§0, last row): built in the Players route (not in `format.schedule_notes`, which Rosters shares),
  appended after `schedule_notes(slates)`, a `Markup` literal template with `weekday(slates[1].date)` escaped.
- `rosters.py` and every Rosters, Replace, Suggest and Matchup path: **no change** (none of them reads `playing`
  from Players; `rosters.py` only counts).
- Tests in `tests/unit/web/test_tonight_tomorrow.py` (module docstring: "both nights" for Players):
  - `test_two_day_filter_keeps_teams_playing_tonight_or_tomorrow` → rename (`..._tonight_and_tomorrow`) and expect
    **BOS only** with the default fixtures (tonight `GAME` = TBL @ BOS; tomorrow NYR @ BOS, DAL @ CHI). The
    discriminating asserts: TBL (tonight only) and NYR (tomorrow only) are both **out** of `tonight=2`; TBL stays
    in `tonight=1`; ANA (neither) is out.
  - `test_two_day_zero_gp_note_follows_the_filter`: the team set becomes `{"BOS"}`.
  - `test_off_day_tonight_with_games_tomorrow_filters_to_tomorrows_teams` flips: rename (`..._empties_the_list`),
    expect no rows and "No players match.", the chip lit, "No games tonight." shown, and the new note **absent**.
    Add the mirror case (games tonight, none tomorrow): empty, "No games Sat.", no new note.
  - New: both days have games, no shared team (e.g. tomorrow `Game("NYR", "DAL", ...)`): empty list, chip lit,
    "No team plays tonight and Sat." shown once. With a shared team (default fixtures) the note is absent; with
    `tonight=1` it is absent; on Rosters `?tonight=2` with the same no-overlap slates it is absent. Exercise the
    note on a second weekday too (BN-P1 F4), so "Sat" is shown to come from tomorrow's date, not a literal.
  - **Every two-day paging test** (BN-P1 F2) needs more than one page playing **both** nights; `GAMES` tonight with
    `TOMORROW_GAMES` shares only BOS, CHI, DAL and NYR (39 free agents, 68 players), below a page. That covers
    `test_links_forms_and_paging_carry_the_two_day_option_and_search_drops_it`, the tomorrow-only reload and the
    unchanged-slate append tests (both through `_paged`, which asserts `links is not None`), and the Gm colspan
    test's new-night branch. Give each a tomorrow slate with enough shared teams (e.g. most of `GAMES` again);
    in the label-change case keep tomorrow's matchups and change only a start time. Keep some tonight-only and
    tomorrow-only teams in the append fixture and assert the partial holds the exact next slice of the
    both-nights list. Don't weaken any `show_more`/`links is not None` assert.
  - **Marks, Gm and weekday tests** (BN-P1 F3): the marks test reads a DAL row (tomorrow only, so filtered out):
    use a shared team, with its second game untimed to keep the `Sat @CHI`-style assert. The Gm test's
    `NYR == "1"` / `TBL == "1"` under `tonight=2`: assert both are absent there and every listed Gm is `2`; keep
    the Tonight and unfiltered checks. The week-boundary test (empty Sunday, a `Mon @BOS` mark): give that team a
    Sunday game too so the Monday mark is on a row the filter renders.
  - A Rosters guard: `test_..._rosters_...` already pin that Rosters' marks, count and Gm cover both days and
    filter nobody; confirm one asserts a tomorrow-only player (NYR) is still listed on Rosters with `tonight=2`
    and add that assert if none does.
  - **Run the suite after the one-line change and fix every failure it lists**; the list above is from a grep, not
    a run. A failing test that expects OR is updated to AND with a discriminating assert, never deleted.
- Docs (same commit as the code):
  - **SPEC §1** "Added after Phase 1" (lines 63-66): "and **Tonight + tomorrow** to teams with a game today or the
    next Eastern date" → "and **Tonight + tomorrow** to teams with a game both today and the next Eastern date
    (owner, 2026-12-21)".
  - **SPEC §7** item 1 (lines 799-806): "It keeps players whose teams play on either day." → "It keeps players
    whose teams play on both days (owner, 2026-12-21): an off day on either date empties the list, and when both
    days have games but no team plays both, a note says so, naming tomorrow's weekday (\"No team plays tonight and
    Sat.\")." After "(0–2)" add: "With `tonight=2` and its filter on, every listed count is 2." Rosters' text (§7
    item 2) is unchanged.
  - **DECISIONS**: the new entry in §2 below, appended at the end. The 2026-11-27 entry is not rewritten.

## 2. The DECISIONS entry (exact text; developer reflows to 80 columns as the file does)

```
## 2026-12-21 — Players: Tonight + tomorrow means both nights

**What.** On Players, the Tonight + tomorrow chip (`tonight=2`) keeps only
players whose NHL team has a game tonight and on the next Eastern date. It
was either day ("2026-11-27 — Tonight + tomorrow"). The owner asked for it
(2026-12-21): "I really want the AND." This replaces the Players filter of
that entry; the rest of it stands. Rosters is unchanged: its chips choose the
days for the marks, the count and Gm, and filter nobody. Plan:
`docs/plans/both-nights.md`.

**Label.** It stays "Tonight + tomorrow": the owner already reads it as both
nights, and Rosters uses the same label for the same two days.

**Gm.** It stays. While the filter applies, every listed count is 2, as every
count is 1 under Tonight; it keeps the layout steady and still shows the dash
on the unfiltered list when a day is unavailable.

**Missing or empty days.** The filter still applies only when both days'
schedules are available, fresh or stale; otherwise the normal list, the chip
unlit and a note naming the missing day. It never falls back to one day or to
either day: tonight alone would list players who may not play tomorrow. An off
day counts as available, so an off day on either date empties the list. When
both days have games but no team plays both, a note says so ("No team plays
tonight and Sat."), so the empty list isn't mistaken for a fault.

**Alternatives.** A third chip (keep either-day, add both): not asked; the
owner wants this chip changed. Renaming it "Both nights": clearer alone, but
it would differ from Rosters' chip for the same two days.
```

## 3. Phases

One task, one commit (BN-1, developer): the intersection, the note, the tests (§1), SPEC §1 and §7, the DECISIONS
entry. Gates: ruff, mypy, pytest with the coverage gates. No `domain/` change, so no mutmut. The commit's push opens
the draft PR (team-lead), carrying `11f1397` (rule A, DECISIONS on batching) and this plan's local commits beneath
it.

## 4. Risks

- A test fixture that relied on OR to page (the links/paging test) silently loses its Show more: §1 keeps that
  assert strict.
- The note's wording depends on `weekday()`; it is escaped through a `Markup` template like `schedule_notes`.

## 5. Open questions

None for the owner.

## 6. Review

### BN-P1 (quality-mgr, at `e89c88c`): ready with changes, 4 findings (1 Medium, 2 Low, 1 Nit)

Report: `fha-team/docs/reports/BN-P1-quality-mgr.md`. Each finding checked against the code.

| # | Sev | Finding | Triage |
|---|---|---|---|
| F1 | Medium | Two-day Show more links issued before the deploy keep the same fingerprint (labels only), so an open tab pages the both-nights list under either-day rows with no reload. | **Accepted.** Checked: `slate_fingerprint` hashes only labels (`players.py:82-93`). §1: a filter revision in the two-day hash only, one-day pin kept, and a test that an old two-day fingerprint gets the reload. |
| F2 | Low | The plan's "leaves only BOS" was wrong for `GAMES` × `TOMORROW_GAMES` (BOS, CHI, DAL, NYR: below a page); four paging tests need overlapping slates. | **Accepted.** My error (BOS-only holds for the default `GAME` tonight, not `GAMES`). §1 lists all four tests and the exact-slice assert. |
| F3 | Low | Marks (DAL), Gm (NYR/TBL = 1) and week-boundary (Mon mark) tests rest on rows the AND filter drops. | **Accepted.** §1 names each change. |
| F4 | Nit | "Sat" is an example; SPEC's count sentence should name `tonight=2`. | **Accepted.** §1: second-weekday test; SPEC wording adjusted. |

Approved by team-lead with these changes, 2026-12-21.

## 7. Implementation notes

BN-1 (developer, 2026-12-21). After the one-line change the suite failed 11 tests, all in
`tests/unit/web/test_tonight_tomorrow.py` and all listed in §1; each now expects AND. Paging fixtures use
`TOMORROW_PAGED` (tomorrow shares 24 of tonight's teams; ANA and BUF tomorrow only; TBL, EDM, LAK and SEA tonight
only). The note is `_no_team_plays_both` in `players.py`, after `schedule_notes(slates)`. Hand checks: reverting the
intersection fails 7 tests, dropping the fingerprint revision fails the old-link test, and dropping the overlap
check fails the note test.
