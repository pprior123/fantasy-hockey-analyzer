"""The weekly add suggester (plans/weekly-suggester.md): which free agent to add, for whom.

Three parts:

- ``horizon``: the days to plan for (the rest of this matchup week from today, or next
  week) and the adds left, from the snapshot and today's Eastern date. Pure.
- ``load_week``: those days' NHL slates, through the schedule cache. The only I/O.
- ``split_today``: today's slate split at now into the games still to play and the teams
  whose game has started (plans/adds-play-today.md). Pure.
- ``rank`` / ``replace_gains``: the gains, through the lineup optimizer
  (``fha.domain.lineup``). Pure.

Today (league 8076's moves take effect at once): an add can play today if his game hasn't
started. A player of mine whose game has started holds the starting slot the snapshot
shows him in (or is out, if benched), so today has fewer slots; a swap whose drop has
started doesn't count today (an assumption: the app can't tell whether Yahoo lets a
started player be dropped).

The value of a swap is ``Σ over the days [best lineup with the swap - best lineup now]``:
TTLTST x the starts the add would get, minus whom he benches and what the drop loses.
No projections: a player plays when his NHL team has a game and he has no status (or
``DTD``); every other status means he doesn't (SPEC §1, "Added after Phase 1").
Display text is the screens' job; this returns dates, slot types and integer units.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from fha.domain.cap import cap_room, fits, swap_ok
from fha.domain.lineup import (
    LineupPlayer,
    SwapGain,
    best_lineup,
    drop_week,
    units,
)
from fha.services.clock import Clock
from fha.services.league_view import LeagueView, PlayerRow
from fha.services.schedule import Tonight, eastern_date, slates, team_code
from fha.services.teams import drop_cap_hit
from fha.sources.nhl.schedule import ScheduleSource
from fha.sources.yahoo.models import IR_SLOTS, LeagueSnapshot
from fha.storage.repository import Repository

SKATER_SLOTS = ("C", "LW", "RW", "D")  # starting slot types a skater can fill
PLAYS = frozenset({None, "", "DTD"})  # statuses that still play; any other means he sits
DROP_SHARE = 0.5  # drops come from the rated skaters at or below this share (the median)
MIN_GAIN = units(0.005)  # what rounds to 0.00 isn't shown as a gain
TOP = 10


class Week(StrEnum):
    THIS = "this"
    NEXT = "next"


@dataclass(frozen=True)
class Horizon:
    week: Week
    days: tuple[date, ...]  # empty: no days left in that week
    known: bool  # False: Yahoo gave no start or end date for the week
    has_next: bool  # a next week exists (the toggle)
    max_adds: int | None  # the league's weekly add limit; None: unknown
    adds_left: int | None  # None: unknown


@dataclass(frozen=True)
class Suggestion:
    add: PlayerRow
    drop: PlayerRow | None  # None: an open spot, nobody dropped
    gain: int  # units (TTLTST-starts x SCALE)
    starts: int  # the add's starts
    games: int  # the add's games he could play for you with this drop (Starts' M)
    filled: tuple[tuple[date, str], ...]  # the days and slot types he starts in
    cap_ok: bool | None  # None: the cap fit is unknown


@dataclass(frozen=True)
class Gap:
    day: date
    empty: tuple[tuple[str, int], ...]  # (slot type, empty slots) in the best lineup now


@dataclass(frozen=True)
class Ranking:
    gaps: tuple[Gap, ...]
    rows: tuple[Suggestion, ...]
    open_spot: bool


def horizon(snapshot: LeagueSnapshot, today: date, week: Week) -> Horizon:
    """The days to plan for, from today (league 8076's moves take effect at once, so an add
    made today can play today if his game hasn't started; the services split today's slate)."""
    settings = snapshot.settings
    limit = settings.max_weekly_adds
    has_next = snapshot.next_scoreboard is not None
    board = snapshot.scoreboard if week is Week.THIS else snapshot.next_scoreboard
    first = _iso(board.week_start) if board is not None else None
    end = _iso(board.week_end) if board is not None else None
    if first is None or end is None:
        return Horizon(week, (), False, has_next, limit, None)
    start = max(first, today)
    days = tuple(start + timedelta(days=i) for i in range((end - start).days + 1))
    if week is Week.NEXT:
        # The limit resets, unless Yahoo still reports the week that has ended.
        stale = first <= today
        return Horizon(week, days, True, has_next, limit, None if stale else limit)
    mine = snapshot.my_team
    used = mine.roster_adds if mine is not None else None
    if limit is None or used is None or used[0] != settings.current_week:
        return Horizon(week, days, True, has_next, limit, None)
    return Horizon(week, days, True, has_next, limit, max(limit - used[1], 0))


def _iso(text: str | None) -> date | None:
    """A Yahoo week date, or None when missing or not an ISO date (the week is then unknown)."""
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Today:
    """Today's place in the horizon and the NHL teams whose game today has started
    (plans/adds-play-today.md §0). ``index`` None: today is not in the horizon."""

    index: int | None = None
    started: frozenset[str] = frozenset()

    def has_started(self, row: PlayerRow) -> bool:
        return self.index is not None and team_code(row.nhl_team) in self.started


NOT_TODAY = Today()


def split_today(
    dates: Sequence[date], loaded: Sequence[Tonight], today: date, now: float
) -> tuple[list[frozenset[str]], Today]:
    """Each day's teams with a game still to play, and today's started teams. A game today
    has started when its start time is at or before ``now``; one with no start time hasn't.
    Only today's slate is split; later days are whole."""
    playing = [frozenset(s.games) for s in loaded]
    if today not in dates:
        return playing, NOT_TODAY
    index = list(dates).index(today)
    games = loaded[index].games
    started = frozenset(
        team for team, g in games.items() if g.start_utc is not None and g.start_utc <= now
    )
    playing[index] = playing[index] - started
    return playing, Today(index, started)


async def load_week(
    repo: Repository, source: ScheduleSource | None, clock: Clock, days: Sequence[date]
) -> tuple[Tonight, ...]:
    """The horizon's slates, concurrently, through the per-date schedule cache."""
    return await slates(repo, source, clock, days)


def starting_slots(snapshot: LeagueSnapshot) -> dict[str, int]:
    """The league's starting skater slots, in the settings' order."""
    slots: dict[str, int] = {}
    for slot in snapshot.settings.roster_slots:
        if slot.is_starting and slot.position in SKATER_SLOTS:
            slots[slot.position] = slots.get(slot.position, 0) + slot.count
    return slots


def has_open_spot(view: LeagueView) -> bool:
    """Fewer players outside IR slots than the non-IR slots (BN included): an add needs no drop."""
    mine = view.my_team
    if mine is None:
        return False
    active = sum(1 for r in view.roster(mine.team_key) if not r.in_ir_slot)
    room = sum(s.count for s in view.snapshot.settings.roster_slots if s.position not in IR_SLOTS)
    return active < room


def _value(row: PlayerRow) -> float:
    """His TTLTST per start; 0 when unrated (or, defensively, not a finite value >= 0)."""
    ttltst = row.ttltst if row.rating is not None and row.rating.rated else None
    return ttltst if ttltst is not None and math.isfinite(ttltst) and ttltst >= 0 else 0.0


def _lineup_player(row: PlayerRow, slots: Collection[str]) -> LineupPlayer | None:
    """The skater as the optimizer sees him, or None if he can't start (status, position)."""
    if row.is_goalie or row.status not in PLAYS:
        return None
    positions = frozenset(row.eligible_positions) & frozenset(slots)
    return LineupPlayer(row.player_id, positions, _value(row)) if positions else None


def _game_days(row: PlayerRow, playing: Sequence[Collection[str]]) -> frozenset[int]:
    code = team_code(row.nhl_team)
    return frozenset(i for i, teams in enumerate(playing) if code in teams)


def _days(
    roster: Sequence[PlayerRow], slots: Collection[str], playing: Sequence[Collection[str]]
) -> list[list[LineupPlayer]]:
    """Each day's players who can start: outside IR slots, playing, with a game."""
    starters = [
        (row, player)
        for row in roster
        if not row.in_ir_slot and (player := _lineup_player(row, slots)) is not None
    ]
    days: list[list[LineupPlayer]] = [[] for _ in playing]
    for row, player in starters:
        for i in _game_days(row, playing):
            days[i].append(player)
    return days


def _day_slots(
    roster: Sequence[PlayerRow], slots: Mapping[str, int], n_days: int, today: Today
) -> list[dict[str, int]]:
    """Each day's starting slots. Today, a player of mine whose game has started holds the
    starting slot the snapshot shows him in (Yahoo locks it), so today has that many fewer."""
    per_day = [dict(slots) for _ in range(n_days)]
    if today.index is not None:
        held = Counter(r.slot for r in roster if r.slot in slots and today.has_started(r))
        per_day[today.index] = {slot: max(count - held[slot], 0) for slot, count in slots.items()}
    return per_day


def _pair_days(add_days: frozenset[int], drop: PlayerRow | None, today: Today) -> frozenset[int]:
    """The add's game days for this swap: less today when the drop's game today has started
    (assumed: a started player can't be swapped out today)."""
    if drop is not None and today.has_started(drop):
        return add_days - {today.index}
    return add_days


def _share_value(values: Sequence[float], share: float) -> float:
    """The value at ``share`` of the sorted values (interpolated: the median at 0.5)."""
    ordered = sorted(values)
    at = (len(ordered) - 1) * share
    low = math.floor(at)
    high = math.ceil(at)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def drop_options(roster: Sequence[PlayerRow]) -> list[PlayerRow]:
    """Skaters outside IR slots, rated, at or below the median TTLTST of those rated skaters.
    Unrated skaters are never automatic drops (unrated usually means "hasn't played yet")."""
    rated = [
        r
        for r in roster
        if not r.is_goalie and not r.in_ir_slot and r.rating is not None and r.rating.rated
    ]
    if not rated:
        return []
    line = _share_value([_value(r) for r in rated], DROP_SHARE)
    return [r for r in rated if _value(r) <= line]


def _candidates(
    view: LeagueView, slots: Collection[str], playing: Sequence[Collection[str]]
) -> list[tuple[PlayerRow, LineupPlayer, frozenset[int]]]:
    out = []
    for fa in view.free_agents():
        player = _lineup_player(fa, slots)
        add_days = _game_days(fa, playing)
        if player is not None and add_days:
            out.append((fa, player, add_days))
    return out


def add_candidates(
    view: LeagueView,
    playing: Sequence[Collection[str]],
    *,
    today: Today = NOT_TODAY,
    drop: PlayerRow | None = None,
) -> list[PlayerRow]:
    """Free agents who could start: a skater at a starting slot type, not out, with a game
    he could play for you in a swap for ``drop``."""
    slots = starting_slots(view.snapshot)
    return [
        fa for fa, _, days in _candidates(view, slots, playing) if _pair_days(days, drop, today)
    ]


# A drop option's sort key, the drop, its gain, the cap fit and the pair's games.
_Best = tuple[tuple[int, bool, float, str], PlayerRow | None, SwapGain, bool | None, int]


def rank(
    view: LeagueView,
    dates: Sequence[date],
    playing: Sequence[Collection[str]],
    *,
    today: Today = NOT_TODAY,
    top: int = TOP,
) -> Ranking:
    """The best add for each free agent (with his best drop), the top ``top`` by gain, and
    the gaps. ``playing``: for each of ``dates``, the NHL team codes with a game still to
    play (``split_today``); ``today``: today's index and started teams."""
    if len(dates) != len(playing):
        raise ValueError("one set of playing teams per date")
    mine = view.my_team
    if mine is None:
        return Ranking((), (), False)
    slots = starting_slots(view.snapshot)
    roster = view.roster(mine.team_key)
    days = _days(roster, slots, playing)
    per_day = _day_slots(roster, slots, len(dates), today)
    open_spot = has_open_spot(view)
    room = cap_room(view.cap, mine.payroll)
    drops: list[PlayerRow | None] = [*([None] if open_spot else []), *drop_options(roster)]
    weeks = [drop_week(days, per_day, d.player_id if d else None) for d in drops]
    hits = [drop_cap_hit(mine, d) if d else None for d in drops]
    rows: list[Suggestion] = []
    for fa, player, add_days in _candidates(view, slots, playing):
        best: _Best | None = None
        for drop, week, hit in zip(drops, weeks, hits, strict=True):
            ok = fits(fa.aav, room) if drop is None else swap_ok(room, hit, fa.aav)
            if ok is False:
                continue
            pair_days = _pair_days(add_days, drop, today)
            result = week.gain(player, pair_days)
            # The highest gain; on a tie the open spot, then the weakest drop, then the id.
            key = (
                -result.gain,
                drop is not None,
                _value(drop) if drop else 0.0,
                drop.player_id if drop else "",
            )
            if best is None or key < best[0]:
                best = (key, drop, result, ok, len(pair_days))
        if best is None or best[2].gain < MIN_GAIN:
            continue
        _, drop, result, ok, n_games = best
        filled = tuple((dates[i], slot) for i, slot in result.filled)
        rows.append(Suggestion(fa, drop, result.gain, result.starts, n_games, filled, ok))
    rows.sort(key=lambda s: (-s.gain, -_value(s.add), s.add.name, s.add.player_id))
    return Ranking(_gaps(dates, days, per_day), tuple(rows[:top]), open_spot)


def _gaps(
    dates: Sequence[date],
    days: Sequence[Sequence[LineupPlayer]],
    per_day: Sequence[Mapping[str, int]],
) -> tuple[Gap, ...]:
    """Each day's starting slots the best lineup leaves empty (today: among those no started
    player holds)."""
    gaps = []
    for day, players, slots in zip(dates, days, per_day, strict=True):
        taken = list(best_lineup(players, slots).assignment.values())
        empty = tuple(
            (slot, count - taken.count(slot))
            for slot, count in slots.items()
            if count > taken.count(slot)
        )
        gaps.append(Gap(day, empty))
    return tuple(gaps)


def replace_gains(
    view: LeagueView,
    drop: PlayerRow,
    rows: Sequence[PlayerRow],
    playing: Sequence[Collection[str]],
    *,
    today: Today = NOT_TODAY,
) -> dict[str, SwapGain]:
    """Replace's Week + and Starts: each free agent in ``rows`` swapped for ``drop``."""
    mine = view.my_team
    if mine is None:
        return {}
    slots = starting_slots(view.snapshot)
    roster = view.roster(mine.team_key)
    per_day = _day_slots(roster, slots, len(playing), today)
    week = drop_week(_days(roster, slots, playing), per_day, drop.player_id)
    gains = {}
    for fa in rows:
        player = _lineup_player(fa, slots)
        if player is None:  # he can't start: the swap only loses what the drop would have
            player = LineupPlayer(fa.player_id, frozenset(), 0.0)
            add_days: frozenset[int] = frozenset()
        else:
            add_days = _pair_days(_game_days(fa, playing), drop, today)
        gains[fa.player_id] = week.gain(player, add_days)
    return gains


def games(
    row: PlayerRow,
    playing: Sequence[Collection[str]],
    *,
    today: Today = NOT_TODAY,
    drop: PlayerRow | None = None,
) -> int:
    """His NHL team's games over the horizon that he could play for you in a swap for
    ``drop`` (Starts' M)."""
    return len(_pair_days(_game_days(row, playing), drop, today))


@dataclass(frozen=True)
class WeekPlan:
    horizon: Horizon
    slates: tuple[Tonight, ...]  # one per horizon day
    missing: tuple[date, ...]  # days whose schedule is unavailable
    ranking: Ranking | None  # None: nothing to rank (no days, an unknown week, a missing day)

    @property
    def stale(self) -> tuple[Tonight, ...]:
        return tuple(s for s in self.slates if s.state == "stale")


async def plan_week(
    view: LeagueView,
    repo: Repository,
    source: ScheduleSource | None,
    clock: Clock,
    week: Week,
) -> WeekPlan:
    """The horizon, its slates and the ranking. Any unavailable day blocks the ranking:
    never a value from part of the week. With no adds left only the gaps are shown."""
    today = eastern_date(clock)
    plan = horizon(view.snapshot, today, week)
    if not plan.known or not plan.days:
        return WeekPlan(plan, (), (), None)
    loaded = await load_week(repo, source, clock, plan.days)
    missing = tuple(s.date for s in loaded if s.state == "unavailable")
    if missing:
        return WeekPlan(plan, loaded, missing, None)
    top = 0 if plan.adds_left == 0 else TOP
    playing, started = split_today(plan.days, loaded, today, clock.now())
    ranking = rank(view, plan.days, playing, today=started, top=top)
    return WeekPlan(plan, loaded, (), ranking)
