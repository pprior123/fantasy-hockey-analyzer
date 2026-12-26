# Fantasy Hockey Roster Analyzer — Specification

Status: Phase 1 spec, ready for build. Supersedes the original planning draft
(`nhl-fantasy-app-plan.md`, see git history).

## 1. Product

A private, single-user web app for managing one Yahoo NHL fantasy team.
It replaces an Excel workbook whose core value is a custom player rating,
**TTLTST**, shown next to each player's salary (AAV).

- **User:** one person (the owner). No accounts, no sharing.
- **League:** Yahoo NHL league ID `8076`. 8 managers. Head-to-head categories,
  weekly matchups (Mon–Sun). Daily lineups. Max 5 waiver acquisitions per
  week. Keeper league: exactly 8 keepers, each paid their full cap hit.
- **Scoring categories (10):** G, A, PPP, PIM, HIT, SOG, BLK, W, GAA, SV%.
- **Roster:** 16 active (3 C, 3 LW, 3 RW, 6 D, 1 G), bench (25 outside IR
  in all), and IR slots (3 IR+ in 2026-27).
  Slot counts are read from Yahoo league settings at runtime (the league
  constitution and earlier notes disagree on bench size).
- **Salary cap:** hard cap, same for all teams, set by the league each season
  (currently $119.6M). Cap hits are PuckPedia's; the league sheet (§4a) records
  them for rostered players, a PuckPedia CSV supplies free agents'. Players in
  IR / IR+ slots and players sent to the minors don't count. A pickup needs cap room first.
  Teams must be compliant from the start of the regular season.
- **Primary device:** phone browser, installable to home screen (PWA).
- **Access:** Yahoo Fantasy Sports API, **read-only**. App created; access
  pending Yahoo's approval (see `docs/DECISIONS.md`, 2026-09-26, "Yahoo API
  access").

### Phase 1 goal

Parity with the spreadsheet: one mobile-friendly view of every player with
salary, TTLTST, percentile, and value, filterable by owner; every team's roster
with its category profile, payroll and cap room; a head-to-head matchup view;
and a cap-aware way to find a replacement for a player. When Phase 1
ships, the owner stops opening Excel.

**Phase 1 ends with a deployed, running app the owner uses day to day.**
Phase 2 is planned from that real use (bugs first, then features), not from
this document.

### Explicitly out of scope for Phase 1

Write access to Yahoo (roster moves), goalie rating model, projections,
rest-of-season or schedule weighting (including games-this-week counts),
historical snapshots, waiver *recommendation* features (drop suggestions,
acquisition counter), trade evaluator, multi-user support. (The Matchup
screen's free-agent shortcut and the Replace view in §7 are filters and sorts
over existing data for a player the owner chose, not recommenders.) Do not build these. Phase 2 and 3
are listed in §10 for context only. (The owner later asked for a weekly add
suggester; it brings drop suggestions and the add count forward: "Added after
Phase 1".)

### Added after Phase 1

- **Updating the owner's own tab** in the league sheet. After a Yahoo roster
  change, the app can apply a clean plan automatically after a page loads
  (owner, 2026-11-27). The owner can also preview and confirm an update by
  hand. Both paths check the cap, edit cell values in the owner's tab only,
  and read it back. Writing requires `FHA_SHEET_WRITE=1`. Yahoo stays
  read-only. See §4a "Writing" and DECISIONS, "Automatic league sheet updates".
- **Tonight's NHL games** appear beside players on Players and Rosters.
  The Players **Tonight** chip filters to teams with a game today in Eastern
  time, and **Tonight + tomorrow** to teams with a game both today and the
  next Eastern date (owner, 2026-12-21). With either option, a **Gm** column
  counts each team's games in those days. The owner asked for Gm on
  2026-11-27, so it comes ahead of the Phase 2 "games-this-week counts"
  candidate (§10). Ratings and roster recommendations are outside this
  feature's scope (DECISIONS, "Tonight + tomorrow").
- **Suggest adds** (owner, 2026-11-27): for the owner's roster, the free agent
  adds worth the most over the rest of the matchup week (or next week), each
  with its best drop. The value of a swap is its **Week +**: TTLTST × the
  starts the add would get in the best daily lineup, minus whom he benches
  and what the drop loses, worked out by an exact lineup optimizer over the
  league's starting slots. The page also shows the adds left against the
  weekly limit. **No projections:** a player plays when his NHL team has a game
  and he has no status (or `DTD`). It doesn't adjust for opponents, guess when
  an injured player returns, or use minutes or line data. See §7.2 and
  DECISIONS, "Weekly add suggester".

## 2. Architecture

```
Phone browser ──HTTPS──▶ Vercel (Python serverless, FastAPI)
                              │
                              ├──▶ Yahoo Fantasy Sports API (OAuth 2.0, read-only)
                              ├──▶ NHL public schedule (read-only)
                              └──▶ Firestore (server-only, service account)
```

- **Runtime:** Python 3.12, FastAPI, deployed to Vercel Hobby (free,
  non-commercial). Nothing runs until a request arrives.
- **UI:** server-rendered Jinja2 templates + HTMX. Mobile-first CSS. No JS
  build step, no SPA framework.
- **Storage:** Firestore (Spark free plan). Accessed **only** from the server
  using a service account. Firestore security rules deny all client access.
- **Refresh model.** Work runs in requests, with no background jobs. If cached
  stats are older than the TTL (default 30 min), refresh from Yahoo, recompute,
  and serve. The Refresh button forces a fetch. An automatic tab update runs
  in a separate request the browser makes after a full page loads (see §4a).
- **Why not browser-only:** Yahoo's API does not permit browser (CORS) calls,
  and the OAuth client secret cannot ship to a browser.

### Serverless constraints (design for these from day one)

- Short function time limits. A full refresh is ~100–150 Yahoo calls with
  the whole-league pool (§4; last season's stats can be cached, since they
  never change); they must run **concurrently** (async `httpx`, bounded
  concurrency, e.g. 8), never sequentially. Target: full refresh under 8
  seconds, measured by the M4.5 recording.
- Ephemeral filesystem. No token files, no SQLite, no local caches in
  production. All persistent state lives in Firestore.
- Cold starts. Keep imports light; avoid heavy dependencies (no pandas in the
  request path).

## 3. Layering and interfaces

Keep the domain pure and the edges swappable. Suggested package layout:

```
src/fha/
  domain/      # pure: models, metric engine, name matcher. No I/O.
  sources/     # YahooSource, SalarySource (CSV) — external data in
  storage/     # Repository protocol + InMemoryRepository + FirestoreRepository
  services/    # orchestration: refresh, import, ranking
  web/         # FastAPI app, routes, templates, auth
scripts/       # one-off CLIs (yahoo_auth.py, extract_golden.py)
tests/
  unit/ integration/ fixtures/
```

Required seams (Protocols), each with an in-memory/fake implementation used in
tests:

- `YahooSource` — league settings, teams, rosters, player pool, season stats
  (`fetch_snapshot`); every team's roster alone (`fetch_rosters`), for the
  automatic tab update (§4a).
- `ScheduleSource` — NHL game slates by Eastern date. The NHL adapter uses
  the shared HTTP client. The demo and tests use synthetic data, including
  an NHL response fixture for the adapter tests.
- `LeagueSheetSource` — the league's shared salary spreadsheet (§4a): per
  team tab, the salary rows, IR rows, the tab's own payroll, and the cap.
  Two grid readers feed one pure parser: Google Sheets API (production) and
  a downloaded `.xlsx` (dev, tests).
- `LeagueSheetWriter` — writes cell values to the owner's tab only (§4a
  "Writing"): the Google Sheets API in production, a recording fake in tests
  and the demo. No `.xlsx` writer.
- `SalarySource` — yields `(name, team, aav)` rows for free agents. Phase 1
  impl: PuckPedia CSV. (PuckPedia has a paid private API; a future impl may
  slot in here.)
- `Repository` — players, stats cache + timestamp, salaries, name bindings,
  aliases, Yahoo tokens, config, NHL schedules by date. A versioned read and
  a conditional put make a compare-and-set for documents with competing
  writers (the league sheet's bindings; DECISIONS 2026-12-10). Firestore
  enforces the put's condition on the server; the dev `LocalJsonRepository`
  checks and writes atomically only within one serialized writer for the
  whole file, so it must not be shared by concurrent processes.
- `Clock` — injectable, so cache-TTL logic is testable.

## 4. Data sources

| Data | Source | Notes |
|---|---|---|
| Settings, teams, rosters | Yahoo API | read-only |
| Player pool + ownership | Yahoo API | every team's roster + every available player, paged 25 |
| Season stat totals | Yahoo API | **source of truth** for stats |
| Last season's stat totals | Yahoo API | pre-season / early-season baseline (§5) |
| Weekly matchups | Yahoo API | league scoreboard, current and next week |
| Today's NHL games | NHL public schedule | Eastern date, regular-season and playoff games, scheduled start times |
| Salaries of rostered players, payrolls, cap | League shared spreadsheet | **source of truth** (§4a) |
| Salaries of free agents | CSV import | PuckPedia export (the sheet only lists rostered players) |

Where both have a rostered player, the league sheet wins.

### 4a. League salary spreadsheet

The league keeps a shared Google Sheet: one tab per team plus a summary tab
holding the cap. Each GM maintains their own tab by hand (the league requires
it within 24 h of roster changes), so layouts differ between tabs: header row
5–7, salary in column F or G, names as "Last, First" or "First Last" (with
nicknames and typos), NHL teams as codes or city names. Tabs also hold GMs'
contact details. Whole tabs are necessarily fetched (the PAYROLL cell's
position is only known after reading), but the app must **never persist, log
or render any cell outside the resolved payroll range, its header row, the IR
rows, and the CAP / PAYROLL cells**; the raw grid is discarded after parsing.

Parsing rule — **key off the tab's own PAYROLL formula, not its labels**:

- The `PAYROLL` cell's formula (followed through at most two cell
  references, e.g. `=SUM(C36)` → `C36 = SUM(F6:F31)`) names a single-column
  range. That column is the salary column and those rows are the counted
  players. Name / position / team are read from the same rows by header.
- Rows labelled `IR` / `IR+` below the range are IR players (salary not
  counted, per league rules). Column A is the only cell read in any other row
  below the range. In an IR-labelled row with no name, the name, position,
  team and salary cells are checked for blankness only (a free IR row for
  the writer); nothing from them is kept.
- The tab's `PAYROLL` value is the team's official payroll. The cap is the
  summary tab's cap cell (each team tab's `CAP` cell references it); a team
  tab whose `CAP` value differs is flagged in the discrepancy report.
- A tab whose formula cannot be resolved to one column range is reported as
  **unrecognized** in Admin, never guessed at.

Reading: production uses the Google Sheets API (values and formulas, one
batched request per refresh) with the Firestore service account; the owner
shares the sheet with that account's email (view-only; Editor once
writing is on, see "Writing" below). The sheet ID comes
from env `LEAGUE_SHEET_ID`. Dev reads a downloaded `.xlsx` at
`LEAGUE_SHEET_XLSX` (under `private/`). Admin also accepts an uploaded
`.xlsx` in any environment, as a fallback when the live read is unavailable
(e.g. before the service account exists, or if sharing is revoked). The
upload path imports `openpyxl` lazily so it stays off the cold-start path.
The demo league (`FHA_DEMO=1`) has a built-in synthetic sheet and
free-agent rows, stored before its first page, unless a sheet is configured
(DECISIONS, "Demo mode: built-in salaries").

Binding: each tab is bound once to a Yahoo team (Admin; suggested by
roster-name overlap), then each sheet row is matched **within that team's
Yahoo roster** (§6). Both bindings are persisted.

Discrepancy report (Admin, and a badge on Rosters): Yahoo roster players
missing from the tab, tab players not on the Yahoo roster, and a tab payroll
that differs from the sum of its matched rows. (The league penalizes
out-of-date sheets; this makes staleness visible.)

Writing (owner's tab only; off unless `FHA_SHEET_WRITE=1`, never in the demo):
Admin → **Update my tab** reads the sheet afresh, compares the Yahoo roster of
the owner's team (`is_owned_by_current_login`) with its bound tab, and plans
value-only edits to the name, position, team and salary cells
(`domain/sheet_update.py`). A dropped player's row is cleared (a salary cell
with no number is cleared too, since it may hold text such as `???`); an added player
fills a cleared row first, then a blank row inside the PAYROLL range, written
as "Last, First" with Yahoo's position and team codes and the cap hit; a player
moving into or out of an IR slot has his four cells copied as parsed (whole
dollars, trimmed text) between the counted range and an empty IR row in the
IR block right below the range. A row with no name (a salary line) is never
dropped. Column A, the header row and every other cell are never written, and rows are never inserted or deleted, so the
PAYROLL range and anything below it stay put. The plan refuses (with every
reason) when the result would be over the cap, the tab disagrees with itself
(PAYROLL is not the SUM of its counted rows within rounding, its CAP differs,
or a row holds a negative salary), the tab as read lists more than 3 players over the
league's slots or its PAYROLL range spans more than twice the roster spots
(it may reach into the contact details), a named IR row lies outside the IR
block right below the range (it may be a contact line: it is named by its row
number only, and never shown as a change or a review row), a cell to change holds a formula, a row to
move has no salary number, a row awaits match review (unless the owner ticks
it as dropped; for a departed player's row, §6, the tick is the only way: "row N
(<name>) may be another player's: tick “drop this row” to add the new player at
the known cap hit"), no free row is left, or an incoming cap hit is unknown. Slot
counts (from the league settings) are checked as invariants. On manual
confirmation, the app fetches the Yahoo roster afresh, re-reads the sheet,
and recomputes the plan. A tick that would change no cell (the new player's row
reads exactly as the departed one's, salary included) has nothing to confirm:
the preview says the row already holds these values and that unbinding and
binding the tab matches it, forgetting the tab's confirmed rows and turning off
Keep my tab in order. A failed Yahoo fetch stops the confirmation. A manual
write requires the same digest as the owner's signed preview (valid for 10
minutes). Every write to the tab (manual or automatic, an update or an
arrange, below) reads the tab's write generation just before the sheet read
whose plan it sends, and claims it when it records its attempt; it sends
nothing if another write holds a live claim ("another write is in progress"),
if it found an expired claim, which it clears so the next request reads afresh
("an earlier write was interrupted: try again"), or if another write started
or finished since its read, or its own claim was lost or ran out before the
send ("the tab changed since it was read"). It releases the claim after
sending, whatever the result; a release that fails keeps other writes waiting
up to 10 minutes, and the result says so. Both paths require every other tab to be protected against the
service account as a whole tab
(`protectedRanges`: no bounds, no unprotected ranges, not warning-only,
`requestingUserCanEdit` false). The owner's tab must be editable by the
service account. The app explains how to unlock the owner's tab and identifies
a protected-cell refusal from Google. The write is one atomic `spreadsheets.batchUpdate`
(`updateCells` per cell, `fields: userEnteredValue`, text as `stringValue`) with a separate
`spreadsheets`-scope token; reads keep `readonly`. A failure before the request
leaves, or a 4xx, means nothing was written. A lost answer (a timeout after
sending or a dropped connection) or another non-200 response leaves the
outcome unknown. The app reads the
tab, and says the write went through (every new cell is there), that no change
shows yet but Google may still apply it (every old cell is), or that the outcome
is unknown (anything else, or the check itself failed). A row the parser skipped
(no name), or a salary cell with no number, is unknown there, never taken as
cleared; only rows it found blank are.
The app binds the rows it
added to their players, then reads the tab back and checks each written cell,
the PAYROLL and that nothing is left to change. The owner shares the sheet
with the service account as Editor and protects every other tab; if their own
tab is protected, its protection must list the service account.

**Automatic update.** With **Auto-update my tab** on (the default), the
first full page to serve an unchecked saved Yahoo generation within its TTL
asks for an update after it loads. Show more fragments and the manual Update
page leave that check to the next eligible full page. The follow-up reads the
exact saved generation from storage. Before anything else touches the sheet,
it reads every team's roster afresh from Yahoo (one `teams/roster` call,
`YahooSource.fetch_rosters`, 10-second limit) and plans, pre-checks, guards
drops and writes from the saved generation with those rosters, never the
cached ones, so a move or a hand fix to the tab made between the fetch and
the check is not written back. The window narrows to the check itself (at
most the 35-second send budget), not to zero: a move or hand fix made while a
check is running can still be reverted, and the next fetch's check corrects
it. Overlapping page loads may each read the rosters for the same generation
(the checked mark is not atomic). That read leaves the cache as it is. A failed or slow read
skips the update ("your Yahoo roster couldn't be checked just now"), with no
fallback to the cached roster; the log entry records the roster's Yahoo date.
A Yahoo move still reaches the tab only at the app's next fetch (Refresh, or
a page opened after the cache expires). A matching stored sheet up to 24 hours
old can settle the check without Google. An older stored sheet or an expired
write attempt requires a fresh read. A clean plan needs edits, no refusals,
and a distinct stored row binding for every drop that identifies a player
who left the roster. The final plan, saved generation, switch and unresolved
attempts are checked before a batch is sent. The last check before sending
reads the drops' row bindings again: if one no longer identifies a player who
left (the row became disputed, §6), nothing is sent. The batch must start
within 35 seconds of the follow-up request.

Both paths record each attempt before sending it and retain the record when
its outcome is uncertain. The automatic path skips while an earlier result
is unresolved. After the attempt's 10-minute window it retains the record
until a fresh sheet read has been saved. The manual preview warns about
unresolved writes and still permits confirmation, except while an
arranging write is unresolved ("an ordering write isn't confirmed yet"), which
refuses it. The follow-up request
shows a banner for writes, skips, failures and uncertain outcomes. Admin
keeps the latest 50 of those results, omitting checks with nothing to change.

**Arranging my tab.** Admin → **Tidy my tab** tidies and orders the owner's
tab. It rewrites only the name, position, team and salary cells of player
rows, as values: each matched row's name, position and team become what the
app writes ("Last, First" and Yahoo's codes; the salary is never changed), and
the counted range is ordered C, LW, RW, D, G, then rows with no recognisable
position, by the position Tidy writes (Yahoo's, not the cell's current text;
its first listed position decides: `C,LW` is a C), then by salary descending,
then by the name Tidy writes, then by the original row. The players fill the counted range's
player rows and its free blank rows in row order, so blank rows come last.
Nameless salary lines (buyouts) and rows the parser skipped keep their place
and are never written. The IR block is tidied in place: arranging never moves
a player into, out of or between IR rows; only an update does that. No row is
inserted, deleted or moved, and column A and every other cell are untouched,
so PAYROLL is unchanged. This is safe because no formula in the league sheet
depends on which row a player is in, only PAYROLL's total over the whole range
(the owner, DECISIONS 2026-12-10 "Arranging the owner's tab: no formula
depends on a player's row"). An arranged tab plans nothing.

It refuses unless, from one fresh read: the tab is in sync
(an update would change nothing and refuse nothing; otherwise "Update your tab
first"); every named row in the counted range
and the IR block is matched, each to a distinct player on the roster ("Row N
needs a match: confirm it in Admin, or drop it on Update my tab"); the name,
position, team and salary columns are four distinct recognised columns ("your
tab's position or team column isn't recognised"); no parsed cell of those rows holds a formula ("row
N holds a formula"); every named row's salary is a whole number of dollars as
read ("row N's salary isn't a whole-dollar number"); every player has a Yahoo
name ("<id>'s name is missing from Yahoo"); and every final row reads as its
own player ("rows N and M would read as the same player", "row N would read
as <player>", or, for a key that was a departed player's row (§6), "row N's tidied
name was another player's row: unbind your tab in Admin and bind it again").
The preview lists the refusals of every condition but the
last together, and the last one's (the final rows' keys) only when there are
none of the others, since keys mean nothing until names and matches are sound;
the confirm reports the first refusal. A row needing a match comes before
"Update your tab first", so a typo is fixed in match review rather than
written as a drop and an add.

The page reads the sheet and the Yahoo roster afresh and shows the moves, the
tidies, the pinned lines and the cells, under a signed preview valid for 10
minutes. Its confirm re-reads both, re-plans, and writes only the same plan,
through the same attempt record, write generation, protections, single batch
and read-back as an update. Unlike an update's confirm, the Tidy page sends no
batch, and "Keep in order" saves no consent, while any earlier write, an
update's included, is unresolved ("an earlier write's outcome isn't known
yet"); "Tidy and keep in order" on a tab it finds already arranged sends
nothing and says so ("Nothing to write: ... is already in order"). The
read-back checks that every edited cell holds its new value, each written
salary exactly, PAYROLL unchanged, and that re-planning finds nothing to do.
Row bindings whose key changes (a tidied name or position) move with their
rows, all or none, by one compare-and-set, only after the read-back passes. The
last check before sending applies the same test to the bindings as they are
then: if a row's or the tab's binding changed since the plan, so that the move
would conflict, nothing is sent ("the tab or your roster changed since the
preview"; the automatic check logs "the tab or your roster changed during the
update"). If one changes after that check, nothing is overwritten and the
result says the cells were written but the ordering isn't verified ("Open Tidy
my tab again").

**Keep my tab in order** is the owner's consent to arrange automatically. It
is turned on only by a confirm on the Tidy page that fully succeeds ("Tidy and
keep in order"), or, on a tab already arranged, by "Keep in order", which
writes nothing to Google. It holds only for the spreadsheet, the tab (its
title and Google tab ID), the Yahoo team and the tab's binding revision as
they were when given. While any of them differs it doesn't hold, and Admin
shows it "on hold"; if they all return, it holds again with no new confirm.
The binding revision changes whenever the tab is unbound and bound again, even
to the same team, so that ends the consent for good: it takes a new Tidy
confirm. Admin's switch turns it off; that always works, arranging off
included. Turning it off stops automatic arranging; automatic updates go on
under Auto-update my tab. Only when consent was stored does turning it off
also bump the write generation: a write (an update or a Tidy, manual or
automatic) that read the generation before the bump and checks its claim after
it refuses ("the tab changed since it was read"); a bump after a write's last
claim check can't change the generation that check already read, but the
checks after it still apply (for an automatic arrange, the consent check and
the deadline). If the bump fails, consent is still off and only the consent
checks apply. A Tidy confirm whose preview was shown before a withdrawal never
turns consent back on: if its write goes ahead, consent stays off ("Keep my
tab in order was turned off meanwhile, so it stays off"), and "Keep in order"
saves nothing.

With consent, a check that an update has nothing to write for reads the sheet
afresh (even when a stored sheet would settle it) and arranges in the same
check. The update goes first, unchanged: if it writes or refuses, that is the
check; a check never sends more than one batch. Otherwise the arrange plans
from its own fresh read and writes if the plan is clean, or logs a skip with
the reason. So a check that reaches the arrange's planning costs two Google
reads, normally three when it writes (the read-back); one whose first fresh
plan has update refusals ends on that read. The flag, the switch, the saved
generation, the unresolved attempts, the rows' bindings and consent (read last)
are checked again before the batch is sent; a withdrawal stops it, logged as
"Keep my tab in order was switched off or no longer holds for your tab" or,
when its generation bump is seen first, as "the tab changed since it was read".
A withdrawal that commits after that final consent check can't stop that one
batch, which may reach Google after "off" has succeeded; the batch only
reorders and tidies, and the next check arranges nothing (an update it has work
for is still written). After a roster change the order comes back at the next
check with no update work, so frequent changes can delay it. A stored copy from
an `.xlsx` upload has no Google tab IDs: the check then reads afresh when the
other identities hold, while Admin shows "on hold" until a live read replaces
the copy.

The banner says "Ordered your tab: N rows moved (C cells)", "Tidied your tab
(C cells)" when no player's row changed, or the reason; Admin's log marks the
entry "ordering write", with "N rows moved" or "Tidied your tab" and the cells
on a full success.
Arranging, manual or automatic, is off unless writing is on
(`FHA_SHEET_WRITE=1`, the live sheet) and never runs in the demo.

**League key:** Yahoo needs `{game_key}.l.8076`. Resolve the current NHL
`game_key` at runtime (games endpoint, `game_codes=nhl`); never hardcode it —
it changes every season.

**Player pool scope:** every rostered player (≈216, any slot) plus every
available player Yahoo lists (owner's decision, 2026-09-26, replacing "the top
~300 available"). So percentiles are over every skater who played, like the
workbook's; players with GP 0 (prospects, minor leaguers) are in the pool but
count in neither N nor the divisors (§5), so paging past them is harmless.
The TTLTST divisors are computed over this pool (see §5).

**Stat ID mapping:** Yahoo identifies stats by numeric IDs. Build the mapping
from the league settings response, not a hardcoded table. This also resolves
whether Yahoo exposes PPP directly (use it if so; otherwise PPG + PPA).

### Yahoo client choice (M2 spike)

`yfpy` and `yahoofantasy` both support NHL but default to token *files*, which
don't work on Vercel. Spend ≤1 hour checking whether either accepts an
externally supplied token and refresh callback. If yes, wrap it behind
`YahooSource`. If not, write a thin `httpx` client (OAuth refresh + JSON
format via `?format=json`). Record the decision in `docs/DECISIONS.md`.

### OAuth consent (one-time, human-in-the-loop)

Yahoo requires an HTTPS redirect URI; the app registers
`https://localhost:8000`. `scripts/yahoo_auth.py`:

1. Prints the Yahoo authorization URL.
2. The owner opens it, clicks Allow. The browser redirects to
   `https://localhost:8000/?code=...` — the page may fail to load; that's fine.
3. The owner pastes the full redirected URL back into the script.
4. The script exchanges the code, then stores the refresh token via the
   `Repository` (Firestore in prod; in dev, a file under the gitignored
   `private/` directory).

Production uses the same flow and redirect URI, run from the owner's machine:
`scripts.yahoo_auth --firestore private/<key>.json` saves the token to the
Firestore project of that service-account key, where the app reads it. The
Yahoo app needs no production redirect URI, and the app has no consent
route (DECISIONS, "M5: Vercel config and production token seeding").

Agents must not attempt this step. It requires the owner.

## 5. Metric engine (must match the spreadsheet)

Pure functions in `domain/`. Seven skater categories only:
**G, A, PPP, PIM, HIT, SOG, BLK.** Goalies are excluded from TTLTST.

```
skaters            = players in the pool who are not goalies (Yahoo position)
eligible(p)        = p in skaters
                     and p.gp > GP_FLOOR_FRACTION * max(gp over skaters)
                     # default 0.02; strictly greater, so GP 0 is never eligible
per82(cat, p)      = p.stat[cat] / p.gp * 82                           # eligible only
k                  = min(TOP_N, #eligible)                             # TOP_N = 20
divisor(cat)       = mean of the k highest p.stat[cat] over eligible players
                     / mean of the k highest p.gp over eligible players * 82
                     # the two top-k lists are ranked independently
norm(cat, p)       = per82(cat, p) / divisor(cat), or 0 if divisor(cat) == 0
TTLTST(p)          = arithmetic mean of norm over the 7 categories
rank(p)            = 1 + #{eligible q : TTLTST(q) > TTLTST(p)}   # competition
                     # ranking: equal scores share a rank (1, 2, 2, 4)
percentile(p)      = (1 - rank(p) / N) * 100
N                  = #skaters in the pool with GP > 0, rated or not
                     # the workbook counts its unrated rows (all GP >= 1)
value(p)           = p.aav / TTLTST(p) / 1_000_000 # None if no AAV or TTLTST == 0
```

The divisor above is the workbook's own formula (`W6:AC6`, found in M1).
The engine also implements the method this spec first described, the mean
of the top-10 per-82 rates over eligible players (`DivisorMethod.TOP_PER82`,
whose `TOP_N` defaults to 10, so switching is one config value). Small
samples inflate it (M1 report in `docs/DECISIONS.md`).
The owner confirmed the workbook method as the default (2026-09-26). The
method, its top-N and `GP_FLOOR_FRACTION` are owner settings (Admin, §7),
saved in the Repository's config; changing one re-rates every player on the
next view.

Rules:

- Goalies never enter any of these computations (GP floor, divisors, N);
  adding or removing goalies from the input changes no skater's output.
- Ineligible players (including GP = 0) are **unrated**: TTLTST, rank,
  percentile and value are all None. They still appear in lists.
- With no eligible players (e.g. before opening night with "This season"
  forced), every player is unrated and the ranking is empty — no error.
- A divisor of 0 (nobody eligible recorded the stat) gives every player
  norm 0 in that category; the category stays in the mean so TTLTST remains
  comparable.
- Ranks are computed over all eligible players and N over all skaters in the
  pool who have played (GP > 0), independent of any UI filter. Unrated
  skaters who played count in N (the workbook ranks them last at 0), so the
  lowest rated player's percentile is above 0 when some are unrated. GP-0
  skaters (IR, prospects, pre-season) don't count, so however many the pool
  holds, no percentile moves. Display order for equal TTLTST:
  name, then player_id; unrated players last.
- `PPP = PPG + PPA` unless Yahoo provides PPP directly.
- Injured players keep their rate stats and stay ranked (owner's explicit call).
- Divisors are **recomputed on every refresh** over the app's pool, never
  stored. (The workbook's divisors turned out to be live formulas, not stale
  statics as first thought: M1 reproduced them exactly.)
- **Parity wins:** if `extract_golden.py` shows the workbook computes
  percentile, rank ties or eligibility differently from the above, M1 follows
  the workbook, updates this section, and records the change in
  `docs/DECISIONS.md`.
- `GP_FLOOR_FRACTION`, the category list, the divisor method and its top-N
  (20 for the workbook method, 10 for per-82) are config, not literals.

### Baseline season (pre-season and early season)

Before opening night every current-season GP is 0, and for the first weeks
per-82 rates are noise. So the engine runs over one season's pool at a time,
never mixing seasons:

- If the current season's max GP over the pool is below `BASELINE_MIN_GP`
  (config, default 10), the default view uses **last season's totals**
  (fetched from Yahoo for the same pool of players). Otherwise it uses the
  current season.
- A season toggle (This season / Last season) overrides the default.
- The UI always labels which season's numbers are shown.

### Team profiles and matchup comparison

Pure functions in `domain/`, built on the per-player norms above:

```
profile_players(team)   = the team's rated skaters, excluding IR / IR+ slots
mean_norm(team, cat)    = mean of norm(cat, p) over profile_players(team)
sd_norm(team, cat)      = population std dev of the same values
team_ttltst(team)       = mean TTLTST over profile_players(team)
matchup(me, opp, cat)   = mean_norm(me, cat) - mean_norm(opp, cat)
trailing(cat)           = matchup(me, opp, cat) < MATCHUP_CLOSE_MARGIN
                          # config, default 0.05: "behind or close"
need_score(p)           = sum of norm(cat, p) over trailing categories
```

A team with no profile players has mean, std dev and TTLTST of None (shown
"—"), and no category counts as trailing against or for it. With one player,
std dev is 0.

**League standings** (`domain/standings.py`), for each team and each column
(the configured categories, and TTLTST), over the teams with a value:

```
rank(T, X)      = 1 + #teams whose value(X) > value(T, X)   # ties share the best
pctl(T, X)      = (1 - (1 + #rated players whose X > value(T, X)) / pool_size) × 100
                  # the players' scale (as for a player), never below 0
gap(T, X)       = next distinct value above value(T, X), minus it   # "to tie"
gap_per82(T, c) = gap(T, c) × divisor(c)   # the mean skater's per-82 rate
heat(T, X)      = min(4, floor((rank - 1) × 5 / (n - 1)))   # 0 best; none if n = 1
```

value is `mean_norm` for a category, `team_ttltst` for TTLTST; a team with no
value has none of these. The team's TTLTST Pctl is where a player rated at the
team's average would rank. It is from rates, a guide, not the league's
standings; the screen says so. Pctl is a step function of the value, so
sorting by it breaks Pctl ties by TTLTST, which keeps the order exactly
TTLTST's.

Goalies are shown with raw W / GAA / SV% only (no model; out of scope).
These compare team *profiles* (rates), not projected weekly totals, which
depend on games played that week (schedule weighting is out of scope). The
UI says so.

### Salary cap

Pure functions in `domain/`. The cap and each team's payroll come from the
league sheet (§4a). `SALARY_CAP` config exists only as an override if the
sheet's cap cell is unreadable. (The constitution's "NHL cap + 7.5%" is out
of date; the sheet is authoritative.)

```
counts(p)          = p is in the tab's PAYROLL range (so not an IR row);
                     false for a player missing from the tab (a discrepancy,
                     flagged per §4a); unknown (None) instead while the tab
                     has counted rows awaiting match review, since one may
                     be his (DECISIONS, M4 review round 9)
payroll(team)      = the tab's official PAYROLL value
cap_room(team)     = cap - payroll(team)
fits(p, team)      = aav(p) <= cap_room(team)
                     # a straight pickup, no drop
room_after(team, drop, add) = cap_room(team) + aav(drop)·counts(drop) - aav(add)
swap_ok(team, drop, add)    = room_after(team, drop, add) >= 0
                     # a Yahoo add/drop, which is one transaction
```

If a team's tab is unrecognized or not yet bound (§4a), its payroll and
cap room are None ("unavailable"): `fits` and `swap_ok` are undefined for
it, so the cap filters exclude its rows and show how many were excluded —
the same treatment as a free agent with no AAV.

`fits` is for pickups without a drop (the Matchup "fits my cap" filter);
`swap_ok` is for add/drop swaps (the Replace view). Acquiring a player who is
currently injured still needs his full cap hit to fit at the moment of
acquisition — he leaves the payroll only once placed in an IR slot — so the
IR status of the incoming player never changes either predicate. League
practice (confirmed by the owner): a Yahoo add/drop is simultaneous, so
`swap_ok` applies; a standalone add followed later by a standalone drop is
not allowed unless the add alone `fits`.

A free agent with no PuckPedia AAV shows "—" and is excluded from cap
filters, with a count of how many were excluded; never treated as 0.

### Golden reference: the owner's workbook

`2025_2026_stats.xlsx` (not committed — see §8). It holds the **2025-26**
season. The app targets **2026-27**, so 2025-26 is also "last season" for the
baseline rule above. Known structure:

- Sheet `Stats Data Source`: raw scraped stats, ~900 players.
- Sheet `Fantasy Analysis`: per-player derived columns; category divisors in
  `W6:AC6` (array formulas over the top 20, see above; the "mean top ten"
  label in `Y4` is wrong); TTLTST in column `AD`, 0 at or below the GP floor;
  ranking table `Table2` (`AE2:AL847`, one row per player row) with
  percentile and `$/TTLTST`; owner's roster in `Table4`
  (`AP2:BK26`); seven other managers' rosters in tables below it; manager
  comparison `Table10` (`BP10:BZ21`).
- Sheet `Salaries`: `TEAM, POS` / name / cap hit, ~830 rows.
- Sheet `Name Aliases`: 57 hand-maintained name fixes.
- Known label bug: row-2 header labels drift from what formulas pull (e.g.
  column `Q` labelled `hits` pulls blocks from `Stats Data Source!AE`, and
  `P` labelled `shortHandedGoals` pulls hits). Trust the formulas, not the
  labels.
- `Fantasy Analysis` covers 845 of the 899 scraped players: its rows pull
  source rows 2–845 and then row 900, skipping 846–899. The golden pool is
  the 845 it rates.
- `Table2` ranks by position (`LARGE(AD, k)`), so tied scores get consecutive
  ranks and its name lookup shows the first tied player twice. The extractor
  gives every player with that score the score's first rank, so the golden
  percentile of a tied player the lookup hides is the extractor's reading,
  not a value the workbook displays (one rated player in 2025-26). Unrated
  players (TTLTST 0) get a null golden percentile.
- Cap hits are looked up by name, so two players with one name (the two Elias
  Petterssons) get the same cap hit. The app binds by player ID (§6).

`scripts/extract_golden.py` reads the workbook once with `openpyxl`
(`data_only=True`) and writes committed JSON fixtures:

- `tests/fixtures/golden_players.json` — per player: source ID, name, team,
  position, GP, the 7 raw stats, workbook TTLTST, percentile (null when
  unrated), AAV.
- `tests/fixtures/golden_divisors.json` — the `W6:AC6` values.
- `tests/fixtures/alias_seed.json` — the 57 aliases.

Golden tests:

1. **Exact parity:** with divisors *injected* from `golden_divisors.json`,
   the engine reproduces workbook TTLTST for every eligible player within
   `1e-3`, and percentiles within `0.1`.
2. **Divisor recompute:** with divisors *computed*, compare with the
   workbook's `W6:AC6`. The workbook method reproduces them (asserted);
   `scripts/divisor_report.py` also compares the top-10 per-82 method, and
   its output is in `docs/DECISIONS.md` with, per category, how many divisor
   contributors have GP below 20% of the max, so the owner can judge whether
   small samples skew the divisors (and whether a separate, higher floor for
   divisors is wanted — an owner decision, not an M1 change).

## 6. Name matching (salary ↔ Yahoo player)

Salary rows are matched to Yahoo `player_id` **once** and the binding
persisted. Never re-match by name on every request. An automatic match of a
league-sheet row is saved only while the player isn't bound at another row
key of that tab (`docs/plans/tab-order.md` §0.9); the owner's confirms are
unaffected.

A row is **left** when its stored binding names a player who isn't on the tab's
roster now (`docs/plans/stale-row-salary.md` §2.1). On the owner's tab a left row
is never matched to another player, by the cascade, an alias or a confirm, since
its salary is the old player's. If the cascade finds nobody, it is a dropped
player's row. If it finds someone, the row is **disputed** (it may have been
retyped by hand): it awaits review, takes no player, and its binding is replaced
by one that names nobody, so it stays left even if the old player returns, and it
never proves an automatic drop. Only a check made with a roster just read from
Yahoo and a sheet just read replaces it (the automatic check's and a manual
confirm's own plan): a page's cached roster can be older than a row the app has
just added, so a page shows the row as disputed and saves nothing. The way out
is "drop this row" on Update my tab. An undisputed left row whose player
returns is his again. On the other tabs a left row is matched by name again, as
its manager keeps it. Unbinding a tab forgets its row bindings, and with them
which rows are left.

League-sheet rows are matched **only against the bound Yahoo team's roster**
(~27 candidates), which makes surname-only entries ("Andersen") and typos
("Oetterger") resolvable: a unique surname within the roster is a match,
unless the row's team or position group contradicts that player (then it is
a candidate for confirmation, owner's decision 2026-09-26); fuzzy matches
are still candidates needing confirmation. A name-only match whose position group
contradicts, and whose team doesn't confirm it (no team on the row, as in
PuckPedia rows, or none mapped for the player), is likewise only a
candidate. Position group also breaks ties (DECISIONS, M3 matcher). PuckPedia rows use
the full cascade against the whole pool. Names may be "Last, First"; the
normalizer handles both orders.

Team codes differ between sources (Yahoo `TB`, PuckPedia `TBL`, the sheet's
"Tampa Bay" or typos like `CLS`). A canonical NHL team map in `domain/`
(codes, Yahoo abbreviations, city and nickname variants) normalizes team
before any "+ team" step; an unmapped team string is treated as unknown
(skips steps 1–2) and reported in Admin, never guessed.

Cascade:

1. Exact name + team.
2. Normalized name + team (strip accents, lowercase, drop punctuation,
   nickname table: Matt/Matthew, Mitch/Mitchell, Alex/Alexander, …).
3. Normalized name only (if unique).
4. Fuzzy (`rapidfuzz`, score ≥ 90) → **candidate only**, requires owner
   confirmation on the review screen.

**League-sheet row review (Admin).** A row the cascade doesn't bind is shown in
Admin with suggestions; nothing binds until the owner confirms one (DECISIONS,
2026-12-10 "Smarter match suggestions"; `domain/match_suggest.py`,
`services/match_review.py`). Admin only: page loads and the sheet writer don't
rank.

- **Which rows.** Unbound rows with a name, counted or inside the IR block (the
  writer's rule). A nameless line (a buyout) is listed without controls; an
  IR-labelled row below the block isn't listed (it may be a contact line). The
  confirm endpoint refuses any other row, and still accepts only a player on
  the tab's Yahoo roster. It writes only while the row's stored binding is the
  one the owner's report saw ("the row's match changed: check it again"). It
  also refuses a row whose key (normalized name and position group) another
  row of the tab shares, listed or not: binding it would put both rows on one player. The refusal, shown on the row in place of
  its controls, names the rows by number only ("rows 9 and 22 read the same
  (name and position); change one in the sheet").
- **A departed player's row has no controls**, and the endpoint refuses it for
  the same reason. On the owner's tab, a left row or one with the stale-row hint:
  "Row N looks like another player's, so matching it would bring the old salary
  along. Update my tab drops it and adds the new player." On another tab, a left
  row the cascade can't match: "Row N belonged to a player who isn't on this
  roster now. Only the tab's manager can fix it, in the sheet."
- **Rows the page doesn't list stay unseen.** Admin's "Unknown NHL teams"
  warning reads only the listed rows' team cells. When a tab's only
  discrepancy is unlisted rows, its badge says so by row number only ("Row 31,
  outside the IR block, isn't matched (not shown)"); the roster and league
  pages' "sheet differs" badges are unchanged.
- **Suggestions: the top 3 of the tab's roster**, ranked after the whole tab's
  collision check, by a score in points: the **name**, 0–100 (the best of the
  roster-scope name score and *initial + surname*: "J. Smith" scores 90
  against a J. whose surname's `fuzz.ratio` is at least 85, comparing the
  normalized text after the initial, so "J-Smith" scores 90 too); the **position**,
  +10 for a code the row shares with the player's Yahoo eligible positions,
  +4 for the same F / D / G group, -10 for a contradicting group; the **NHL
  team**, +10 when equal (a different team costs nothing, trades are common);
  **taken**, -20 for a player already matched to another row. No salary
  signal. Ties go to the name score, then name and ID. Each button reads
  "Name · Pos · reasons", e.g. `LW ✓ · TOR ✓ · name 90` or
  `pos ✗ · team ≠ · name 81 · on row 12`.
- **The stale-row hint.** When no roster player's name scores 90 or more, an
  exact or normalized name lookup over the other teams' rosters, then the
  available players (the bound roster excluded, each player once), may find
  exactly one player: "Looks like **Bob Smith** (TOR), on **Team X**: a stale
  row" (or "available in Yahoo"). When the row's NHL team is known, he must be
  on it. On the owner's tab, if nobody by that name is on that team, exactly
  one player by that name is enough, whatever his team (or if he has none),
  since the sheet's team may be out of date.
  Never a binding; zero or several hits give none. On the owner's tab it also
  blocks a match (above); on the others it is a hint only, since a manager's
  wrong name must stay matchable.
- **Choose from roster.** A select of every player on the roster by name,
  "Name · Pos · Team", with "(on row N)" for matched ones, posting to the same
  confirm endpoint. It starts on an empty "Pick a player" placeholder and is
  required, so a stray tap binds no one.

Seed the alias table from `alias_seed.json`. Every seed alias is also a test
case.

Salary import is **idempotent**: re-importing the same CSV (or re-reading an
unchanged sheet) updates rows in place. A single-player AAV edit exists for
free agents whose contracts change mid-season.

Salary convention: store the cap hit (AAV). Entry-level contracts with
performance bonuses: store base cap hit in Phase 1, and keep a nullable
`cap_hit_with_bonuses` field so the convention can change without a migration.

## 7. Screens (Phase 1)

All must be usable at 390 px width.

Common to the tables: a **Categories** toggle swaps the salary columns
(AAV · $/TTLTST) for the 7 category norms, since all of them will not fit at
390 px. Players and Rosters also have **Totals**: the 7 raw season totals,
which show when a high rating rests on few games (DECISIONS, "Totals view").
A season label and toggle per §5.

1. **Players** — table: Name · Pos · Team · Owner · GP · TTLTST · Pctl · AAV ·
   $/TTLTST. Tap a header to sort. Filter chips: All / My Team / Free Agents /
   Taken. Free Agents is the default, and a name search starts from All.
   Filter by team, position, and min GP. Tap a row
   to expand the 7-category norm breakdown. Sticky header. Last-refreshed time
   and a Refresh button. 100 rows at a time, with a **Show more** button that
   appends the next 100; players with 0 GP are hidden unless asked for (not
   on a single team's list), and the count says how many (DECISIONS, "Players:
   100 rows at a time"). Rank and percentile stay over the whole league.
   A **name search** box finds players by part of a name (every word, any
   order, accents and punctuation ignored, not fuzzy) whoever owns them, 0-GP
   players included; a search starts from the whole league, and the filters
   then narrow it (DECISIONS, "Players: name search").
   **Tonight** adds a filter for players on teams with a game on today's
   Eastern date. It combines with the owner and team filters. Opening Players
   with Tonight alone lists free agents. A new search or Clear resets Tonight.
   Marks below the NHL team code show the opponent, home or away, and the
   scheduled time in ET when available. Show more carries the date and asks for
   a reload if Eastern midnight passed. If the schedule is unavailable, the
   page shows the normal list for its other filters and leaves Tonight unlit.
   **Tonight + tomorrow** (`tonight=2`) is a second chip, exclusive with
   Tonight. It keeps players whose teams play on both days (owner,
   2026-12-21): an off day on either date empties the list, and when both
   days have games but no team plays both, a note says so, naming tomorrow's
   weekday ("No team plays tonight and Sat."). It filters only when both
   days' schedules are available; otherwise the page shows the normal list
   and a note names the missing day. With this option on, tomorrow's marks
   follow tonight's, each prefixed with the weekday (`Sat vs NYR 1:00p`).
   With either chip's parameter set, a **Gm** column after Team counts the
   team's games in the chosen days (0–2). With `tonight=2` and its filter
   on, every listed count is 2. It is not sortable, and it shows a dash when
   a needed day is unavailable.
2. **Rosters** — team picker (default: the owner's team). The team's players
   with the same metrics, plus the team profile (§5: mean norm per category
   with standard deviation, and mean TTLTST), payroll, cap room (over-cap in
   red; "unavailable" when the tab is unrecognized or unbound; a badge when
   the discrepancy report for the team is non-empty). Goalies listed with raw W / GAA / SV%
   and their AAV (no TTLTST). In Phase 1 goalies count toward the cap, and my
   goalies can be replaced like skaters; their Yahoo rank and any other goalie
   view are deferred (owner, 2026-09-27; issue #7).
   Skaters and goalies have the same opponent and time marks as Players. The
   Tonight count covers players outside IR slots whose NHL teams have a game,
   including goalies and injured players in other slots. An unavailable
   schedule hides the count. Two chips, **Tonight** (the default) and
   **Tonight + tomorrow** (`tonight=2`), choose the days; they don't filter.
   With the second chip on, tomorrow's marks show too, and the line reads
   "Tonight + tomorrow: N games for M of K players". It is hidden when either
   day is unavailable. A **Gm** column (after Slot for skaters, after Team for
   goalies, where it counts team games, not starts) counts each team's games
   in the chosen days, with a dash when a needed day is unavailable.
   - **Replace** (owner's team): tap a player to see free agents eligible at
     any of that player's positions, ranked by TTLTST, each with ΔTTLTST,
     cap room after the swap (`room_after`), and per-category deltas. Toggle:
     only swaps where `swap_ok` holds. Week chips: **Any time** (the default,
     as before, with no schedule read), **This week**, **Next week**. With a
     week chosen, Replace lists every free agent the suggester would consider
     (a skater at C, LW, RW or D, not out, with a game that week he could
     play for you), at any position, since Week + is position-free. **Week +**
     and **Net starts** columns price each one swapped for this drop, and rows
     sort by Week +. Net starts is defined under Suggest adds below. The week's days start today, under the same rules as Suggest
     adds below: when this drop's game today has started, a free agent whose
     only game that week is today isn't listed. A goalie or an IR-slot drop
     has no week chips: goalies aren't in the lineup model, and an
     IR-slot drop frees no active spot. A week that can't be priced whole
     shows a note, dashes, and the drop's positions in the TTLTST sort.
   - **Suggest adds** (`/rosters/suggest`, linked from Rosters on the owner's
     team; `week=this` by default, or `next`). The page shows:
     - the days planned for: from today to the week's end, or next week from
       the later of its start and today. Today counts only the games that
       haven't started; a player of mine whose game has started keeps his slot
       (or his bench spot) for today, and a swap whose drop has started doesn't
       count today. Today's line says "(today counts only games that haven't
       started)";
     - "Adds left: N of M", from the league's `max_weekly_adds` and the owner's
       `roster_adds`, used only when Yahoo's coverage week is the current week,
       else "unknown"; next week shows the reset limit, unless Yahoo's next
       week has already begun (then unknown);
     - a line that available players may be on waivers, and that a player on
       waivers can't play until his claim clears;
     - a **Gaps** table: the starting slots the best lineup leaves empty each
       day (today: among the slots no started player holds);
     - the **top 10 adds**. Each shows its best drop (or "open spot" when the
       roster has room), Week +, **Net starts** (`+2`, `0`, `-1`: the team's
       starts over the planned days with the swap minus without it, in the
       best daily lineups, from the same solves as Week +, over every planned
       day; so the drop's lost starts and anyone the add benches count;
       skaters only; shown, never ranked by), Fills ("Sat C, Mon D": the add's
       own starts, so Fills can list two days beside a net of 0),
       the drop's status badge, a mark when the cap fit is unknown, and a
       Replace link for that drop and week.

     Drops come from the rated skaters outside IR at or below the median
     TTLTST; unrated skaters are never automatic drops. A swap that doesn't fit
     the cap (`swap_ok` False) is never suggested. Gains under 0.005 aren't
     listed. An add's best drop is the one with the highest gain; ties go to
     the open spot, then the lowest TTLTST, then the player id. Rows rank by
     Week +, then the add's TTLTST.

     With no adds left this week, the page shows the gaps but no adds. If any
     day's NHL schedule is unavailable, it shows no suggestions and names the
     days, never a value from part of the week. Stale days are used, with
     their age.
3. **League** — one row per team: mean TTLTST, its Pctl (the Players scale),
   and the mean norm per category or payroll and cap room (replaces the
   workbook's manager comparison, `Table10`). Each value shows its rank among
   the teams; category cells are shaded by that rank (§5, "League
   standings"). Sorted by any column, Pctl best first by default; the owner's
   row is bold, not pinned.
   Tap a team for its ranks, percentiles, gaps to tie the next team up, and a
   link to it in Rosters. "My gaps" above the table lists the owner's rank and
   per-82 gap in each category. These are information, not recommendations
   (§1).
4. **Matchup** — the owner's opponent for the current week and next week
   (week switch). Side-by-side team profiles per category with the
   difference; trailing categories (§5) highlighted. Goalies raw. A "Free
   agents who help here" link opens a dedicated page (`/matchup/free-agents`)
   listing free agents sorted by `need_score`, with a "fits my cap" filter.
5. **Admin** — league sheet status (last read, per-tab parse status incl.
   unrecognized tabs, tab ↔ Yahoo team binding, discrepancy report);
   PuckPedia CSV import for free agents; match review (unmatched row vs. top
   3 candidates, tap to bind, or dismiss a row no candidate fits, undoably);
   single-player AAV edit; force refresh; **Update my tab** (§4a
   "Writing": the edits before → after, cap room before and after, a "drop
   this row" tick for rows awaiting review, and Confirm when writing is on;
   a Rosters badge links to it when the tab is out of date). With writing on,
   Admin also shows **Auto-update my tab**, **Automatic updates**, **Tidy my
   tab** and the **Keep my tab in order** switch (§4a "Arranging my tab"). The
   configuration includes the rating settings: divisor method (workbook by default, or
   per-82), divisor count (default 20; switching method pre-fills that
   method's default unless the owner typed a count), and GP floor fraction
   (default 2%). The form shows the settings in use and warns that saving
   re-rates every player; invalid values are rejected with a message. The
   settings in use are shown next to the season label on rated tables.

Footer on every page: "Fantasy data provided by Yahoo Fantasy" linking to
Yahoo Fantasy (required attribution).

### App authentication

Single password from env var `APP_PASSWORD`, verified once, then a signed,
HttpOnly, Secure session cookie (long-lived). No user table.

## 8. Secrets and data hygiene

- Secrets live in `.env` locally and in Vercel environment variables in
  production: `YAHOO_CLIENT_ID`, `YAHOO_CLIENT_SECRET`, `APP_PASSWORD`,
  `SESSION_SECRET`, `FIRESTORE_PROJECT_ID`,
  `FIRESTORE_SERVICE_ACCOUNT_JSON` (the key's JSON content, not a file path —
  there is no persistent filesystem on Vercel), and `LEAGUE_SHEET_ID`.
  Optional: `LEAGUE_SHEET_SERVICE_ACCOUNT_JSON` (a key for the sheet only;
  the Firestore key otherwise) and `FHA_SHEET_WRITE=1` (§4a "Writing").
- **Never** commit, print, log, or echo secret values. Never read `.env` into
  output. Tests never need real secrets.
- The owner's workbook, the league sheet (and its ID), and any salary CSVs
  stay out of git (`private/`, `*.xlsx`, `*.csv` are ignored). Only derived
  JSON fixtures are committed. League-sheet tests use **synthetic** sheets
  that reproduce each layout variant with made-up names — never real tabs.
  They are built in the test code (openpyxl for the `.xlsx` reader, JSON
  grids for the parser), so no `.xlsx` is ever committed. Likewise, sample
  salary CSVs are built in test code; no `.csv` is committed. Service-account
  keys and any other downloaded credentials are saved under `private/`.
  No manager names or contact details anywhere in the repo.
- Firestore rules: deny all client reads and writes. Server uses the service
  account.
- The repository is public. Assume everything committed is world-readable.

## 9. Testing (non-negotiable)

- **Tooling:** `pytest`, `pytest-cov`, `pytest-asyncio`, `hypothesis`,
  `respx` (httpx mocking), `mutmut`, `ruff`, `mypy --strict` on `src/`.
- **CI:** GitHub Actions on every pull request and every push to `main`:
  ruff, mypy, pytest with coverage, per-package coverage gates. CI fails if
  any gate fails.
- **Coverage gates:** ≥ 95% line and branch on `domain/`; ≥ 90% on
  `sources/`, `storage/`, `services/`; ≥ 80% on `web/`. Enforce per package,
  not one global number.
- **No live network in tests.** Yahoo responses are recorded once, sanitized,
  and committed under `tests/fixtures/yahoo/`. Sanitizing strips tokens and
  every `managers` block (`nickname`, `guid`, `email`, `image_url`, …) and
  replaces team names and logos with placeholders (`Team 1` … `Team 8`,
  keeping team keys); player data is public and kept. The sanitizer is a
  script with its own tests, and a test asserts no fixture contains an
  `@`-address or a `managers` key. A test that touches the network fails CI:
  sockets are blocked from collection onward and opting out is rejected
  (loopback-only `allow_hosts` for emulator tests is the one exception).
- **Golden tests** per §5.
- **Property tests** (`hypothesis`) for the engine: GP = 0 and below-floor
  players are unrated without error; input order does not change output;
  goalies in the input change no skater's output; with the top-per-82
  divisor method, when a category's divisor is > 0, the top
  min(TOP_N, #eligible) players in it have mean norm 1 (`pytest.approx`),
  and the workbook method equals it when every eligible player has the same
  GP; TTLTST is invariant (`pytest.approx`) to scaling every
  player's stats by the same factor > 0.
- **Matcher tests:** every seed alias, plus accent, nickname, and
  duplicate-name cases.
- **Mutation testing:** `mutmut` on `domain/`; surviving mutants must be
  killed or justified in the PR. This is the guard against tests that execute
  code without asserting anything.
- **Web tests:** FastAPI `TestClient` for every route, including auth
  redirect, filters, and sort. Templates rendered and checked for key content.
- **Test-first for the engine and matcher.** Write the failing test, then the
  code.

## 10. Milestones

Each milestone ends with CI green and every acceptance criterion met. Do not
start the next milestone until the current one is accepted.

M2–M4 were accepted on synthetic Yahoo-shaped data while Yahoo API access
was pending. Their real-data criteria moved to M4.5 (owner's decision,
2026-09-27; DECISIONS "M2–M4 merged; real-data checks move to M4.5").

### M0 — Scaffolding
- `uv` project, Python 3.12, `src/` layout, ruff, mypy, pytest config.
- GitHub Actions CI running all gates (with a placeholder test).
- `.gitignore` extended: `private/`, `*.xlsx`.
- `docs/DECISIONS.md` created.
- **Accept:** fresh clone → `uv sync && uv run pytest` passes; CI green.

### M1 — Metric engine (no Yahoo)
- `scripts/extract_golden.py` → the three fixtures in §5.
- `domain/` models + engine per §5.
- **Accept:** both golden tests pass (exact parity within tolerance;
  divisor recompute reported in DECISIONS.md); property tests pass; `domain/`
  coverage ≥ 95%; `mutmut` survivors resolved.

### M2 — Yahoo source
- Client spike + decision (§4). `YahooSource` implementation.
- `scripts/yahoo_auth.py` consent flow (§4).
- Game-key resolution, stat-ID mapping from league settings, rosters (with
  slot, so IR / IR+ is known), player pool, current- and last-season stats,
  league scoreboard for the current and next week. Concurrent fetch with bounded concurrency; token refresh
  on 401.
- The recording and sanitizing scripts (`scripts/record_yahoo.py`,
  `scripts/sanitize_yahoo.py`); the owner runs the recording once after
  consent (M4.5).
- **Accept:** all Yahoo tests pass offline from synthetic Yahoo-shaped
  fixtures; a mocked full refresh completes with calls issued concurrently
  (asserted); last-season stats and next week's opponent are retrieved from
  fixtures. (The real fixtures and the PPP answer moved to M4.5.)

### M3 — Storage and salaries
- `Repository` protocol, `InMemoryRepository`, `FirestoreRepository`
  (integration-tested against the Firestore emulator — first close the
  test network-policy gaps listed in `docs/DECISIONS.md`, "Known network-policy
  gaps for M3"), and a dev-only
  `LocalJsonRepository` (a file under gitignored `private/`) so the app can
  run locally against
  real data before any cloud setup. Never used in production.
- League sheet (§4a): pure parser, `.xlsx` grid reader, Google Sheets API
  grid reader (tested with mocked HTTP; used live from M5), tab ↔ team
  binding, team-scoped matching, discrepancy report.
- PuckPedia CSV import for free agents (idempotent), matcher cascade (§6),
  alias seeding, bindings persisted, single-player edit.
- Refresh service with TTL and injectable `Clock`.
- Rating settings (§5) persisted in the Repository's config and turned into
  the engine's config (strings from storage are validated by it). The cache
  holds raw stats, never ratings, so a settings change needs no refresh.
- **Accept:** parser handles every layout variant seen in the real sheet
  (as synthetic fixtures) and reports an unresolvable tab as unrecognized;
  run locally against the owner's downloaded sheet, every tab parses and its
  payroll matches the sheet's own; matcher tests incl. all seed aliases
  pass; re-import is a no-op; TTL behaviour tested with a fake clock;
  coverage gates met.

### M4 — Web UI
- Players, Rosters, League, Matchup, Admin screens (§7), Categories and
  season toggles, password auth, attribution footer, PWA manifest + icons.
- Team profile, matchup, `need_score` and salary-cap functions in `domain/`
  (test-first).
- Rating settings form in Admin (§7).
- **Accept:** route tests pass; the owner walks through the app on the demo
  league (`FHA_DEMO=1`), on laptop and on their phone over the local network
  at 390 px (done 2026-09-27); all gates green. (The sign-off on real Yahoo
  data moved to M4.5.)

### M4.5 — Yahoo verification
Everything that needs real Yahoo responses. It starts when Yahoo grants API
access (DECISIONS, "Yahoo API access: pending approval").
- The owner re-runs consent if the token has lapsed, then runs
  `scripts.record_yahoo`.
- Sanitize the recording into committed fixtures, with hygiene tests: no
  manager contact details, emails or tokens.
- Replay tests from the real fixtures: game-key resolution, the stat-ID map,
  rosters with slots, the pool, both seasons' stats, and the current and next
  week's scoreboards.
- Answer the PPP question in DECISIONS.md. Record the real refresh time and
  call count against the 8-second target.
- Fix whatever the real data shows, as PRs against `main`.
- **Accept:** all Yahoo tests pass offline from the real fixtures; PPP
  answered; the owner runs the app **locally against real Yahoo data**
  (`LocalJsonRepository`), with the real league sheet and a PuckPedia CSV, on
  laptop and on their phone at 390 px, and signs off; all gates green.

### M5 — Deploy
- Vercel project, env vars, Firestore project with deny-all rules, service
  account. Owner shares the league sheet view-only with the service
  account; `LEAGUE_SHEET_ID` set.
- The owner runs consent into production Firestore
  (`scripts.yahoo_auth --firestore`, §4); first real refresh.
- The setup can start before M4.5 is done; the first real refresh and
  acceptance wait on it (DECISIONS, "M5 starts before Yahoo access").
- **Accept:** owner opens the app on their phone, logs in, sees their roster
  with TTLTST and AAV and next week's matchup; refresh completes within the
  time limit. **This is the Phase 1 target: a running app.**

### Later (context only — do not build)
- **Phase 2:** to be planned from the owner's use of the running Phase 1 app.
  Candidates so far: trade evaluator, tonight's-games lineup helper and
  games-this-week counts (NHL schedule API; a two-day games count, Gm, was
  brought forward in §1), goalie-appearance tracker (the league requires 3 per
  week). Brought forward into §1:
  - exporting the owner's roster to the league sheet, as "Updating the owner's
    own tab";
  - waiver recommendations (drop suggestions) and the weekly add count, as
    "Suggest adds".
- **Phase 3:** history snapshots, schedule/rest-of-season weighting, goalie
  model, keeper-value view.

## 11. Open questions

1. ~~Keeper count and cost~~ — resolved: exactly 8, each paid full cap hit.
2. Whether Yahoo exposes PPP directly — resolved in M4.5, from real league
   settings (the code handles both).
3. Firestore vs. a free Postgres (e.g. Neon) — Firestore is the default;
   revisit only if the Repository implementation fights it.
4. PuckPedia CSV export columns — owner to supply the header row before M3.
5. ~~Divisor method~~ — resolved: the workbook's (top-20 totals over top-20
   GP) is the default; method and count are owner settings (§5, §7).
6. `BASELINE_MIN_GP` (default 10) and whether IR / IR+ players should count
   in team profiles (default: no) — revisit after the owner tries the app.
7. ~~Add/drop cap timing~~ — resolved: an add/drop is simultaneous
   (`swap_ok`); a standalone add must `fits` on its own.
8. Sheet layout drift between seasons: the parser keys off each tab's
   PAYROLL formula, so relabelled headers are fine; an unresolvable tab is
   flagged, not guessed. Revisit if GMs restructure tabs.
