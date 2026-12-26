"""Match suggestions for a league-sheet row the cascade couldn't bind. Pure.

The plan is ``docs/plans/smarter-match.md`` §0.3-0.4. Suggestions only: nothing here
binds a row. ``suggest`` scores every player on the tab's Yahoo roster and returns
the best ``TOP`` with the reasons for each score:

- **name**, 0-100: the best of the matcher's ``name_score`` (roster scope) and the
  initial + surname rule ("J. Smith" against John Smith scores ``INITIAL_SURNAME``);
- **position**: ``POS_OVERLAP`` for a shared position code (the player's Yahoo
  eligible positions), else ``POS_GROUP`` for the same F / D / G group, else
  ``POS_CONTRADICTS`` for a different known group;
- **NHL team**: ``TEAM_SAME`` for the same canonical team; a different one costs
  nothing (trades are common) but says so;
- **taken**: ``TAKEN`` for a player already matched to another row (still listed).

``stale_hint`` names the one player outside the roster the row plainly is, when no
roster player's name is close: an exact or normalized name lookup, never fuzzy.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from fha.domain.matcher import (
    NO_ALIASES,
    Aliases,
    Candidate,
    Query,
    Scope,
    canonical_team,
    name_keys,
    name_score,
    normalize_name,
    surname,
)
from fha.domain.names import PositionGroup

TOP = 3  # suggestions shown for a row
INITIAL_SURNAME = 90.0  # the name score of "J. Smith" against a J. whose surname matches
SURNAME_RATIO = 85.0  # fuzz.ratio of the normalized surnames for them to "match"
POS_OVERLAP = 10.0  # a position code the row and the player share
POS_GROUP = 4.0  # the same F / D / G group, no shared code
POS_CONTRADICTS = -10.0  # both groups known and different
TEAM_SAME = 10.0  # the same canonical NHL team
TAKEN = -20.0  # already matched to another row of the tab
HINT_GATE = 90.0  # a roster name score at least this hides the stale-row hint

# Position codes in display order; each word of a position cell maps to one.
CODES = ("C", "LW", "RW", "D", "G")
_CODE_GROUP = {
    "C": PositionGroup.FORWARD,
    "LW": PositionGroup.FORWARD,
    "RW": PositionGroup.FORWARD,
    "D": PositionGroup.D,
    "G": PositionGroup.G,
}
_WORD_CODE = {
    **dict.fromkeys(("c", "center", "centre"), "C"),
    **dict.fromkeys(("lw", "l"), "LW"),
    **dict.fromkeys(("rw", "r"), "RW"),
    **dict.fromkeys(("d", "ld", "rd", "defense", "defence", "defenseman", "defenceman"), "D"),
    **dict.fromkeys(("g", "goalie", "goaltender", "goalkeeper"), "G"),
}
# Tags that name a group but no position.
_WORD_GROUP = dict.fromkeys(("f", "w", "forward", "wing", "winger"), PositionGroup.FORWARD)
# Two-word positions, matched as whole words ("Cleft Wing" isn't one).
_PHRASES = (
    (re.compile(r"\bleft wing(?:er)?\b"), "lw"),
    (re.compile(r"\bright wing(?:er)?\b"), "rw"),
)
_NON_LETTERS = re.compile(r"[^a-z]+")


@dataclass(frozen=True)
class Suggestion:
    candidate: Candidate
    total: float  # the rank: name score plus the position, team and taken terms
    name_score: float  # 0-100
    reasons: tuple[str, ...]  # e.g. ("LW ✓", "TOR ✓", "name 90")


@dataclass(frozen=True)
class Suggestions:
    top: tuple[Suggestion, ...]  # the best TOP, best first
    best_name: float  # the whole roster's best name score (0 for an empty roster)


@dataclass(frozen=True)
class Outside:
    """A player off the row's roster: on another fantasy team (``owner``) or available (None)."""

    candidate: Candidate
    owner: str | None


def position_codes(raw: str | None) -> tuple[frozenset[str], PositionGroup | None]:
    """A position cell's codes and its group; the group is None if unknown or mixed (``C/D``).

    Casefolded and accent-folded, then split on anything but a letter (``C,LW``, ``_LW``,
    ``L/RW``, ``LW-RW``, ``C.LW``); unknown words are ignored; group-only tags (``F``,
    "Wing") give a group and no code.
    """
    if raw is None:
        return frozenset(), None
    folded = unicodedata.normalize("NFKD", raw.casefold())
    letters = "".join(ch for ch in folded if not unicodedata.combining(ch))
    text = " ".join(_NON_LETTERS.split(letters))
    for phrase, code in _PHRASES:
        text = phrase.sub(code, text)
    words = text.split()
    codes = frozenset(_WORD_CODE[w] for w in words if w in _WORD_CODE)
    groups = {_CODE_GROUP[c] for c in codes} | {_WORD_GROUP[w] for w in words if w in _WORD_GROUP}
    return codes, groups.pop() if len(groups) == 1 else None


def _player_codes(p: Candidate) -> tuple[frozenset[str], PositionGroup | None]:
    """From Yahoo's eligible positions; without them, from the display position."""
    return position_codes(",".join(p.eligible) if p.eligible else p.position)


def _initial_surname(names: Sequence[str], p: Candidate) -> float:
    """``INITIAL_SURNAME`` if a row name is an initial plus a surname matching the player's."""
    theirs = normalize_name(p.name)
    their_surname = surname(p.name)
    for n in names:
        first, _, rest = normalize_name(n).partition(" ")
        if (
            len(first) == 1
            and rest
            and theirs.startswith(first)
            and fuzz.ratio(rest, their_surname) >= SURNAME_RATIO
        ):
            return INITIAL_SURNAME
    return 0.0


def _position(
    row: tuple[frozenset[str], PositionGroup | None], p: Candidate
) -> tuple[float, str | None]:
    row_codes, row_group = row
    codes, group = _player_codes(p)
    shared = row_codes & codes
    if shared:
        return POS_OVERLAP, "/".join(c for c in CODES if c in shared) + " ✓"
    if row_group is None or group is None:
        return 0.0, None
    if row_group is group:
        return POS_GROUP, str(row_group)
    return POS_CONTRADICTS, "pos ✗"


def _team(team: str | None, p: Candidate) -> tuple[float, str | None]:
    theirs = canonical_team(p.team)
    if team is None or theirs is None:
        return 0.0, None
    if theirs == team:
        return TEAM_SAME, f"{team} ✓"
    return 0.0, "team ≠"


def _taken(rows: Sequence[int]) -> tuple[float, str | None]:
    ordered = sorted(rows)
    if not ordered:
        return 0.0, None
    label = "row" if len(ordered) == 1 else "rows"
    return TAKEN, f"on {label} " + ", ".join(map(str, ordered))


def _names(query: Query, aliases: Aliases) -> tuple[str, ...]:
    return aliases.targets(query.name) or (query.name,)


def suggest(
    query: Query,
    roster: Sequence[Candidate],
    taken: Mapping[str, Sequence[int]],
    aliases: Aliases = NO_ALIASES,
) -> Suggestions:
    """The roster's best ``TOP`` for ``query``; ``taken``: player ID -> the rows matched to him."""
    names = _names(query, aliases)
    row_position = position_codes(query.position)
    team = canonical_team(query.team)
    scored: list[Suggestion] = []
    for p in roster:
        name = max(name_score(names, p, Scope.ROSTER), _initial_surname(names, p))
        pos, pos_reason = _position(row_position, p)
        nhl, team_reason = _team(team, p)
        penalty, taken_reason = _taken(taken.get(p.player_id, ()))
        reasons = (pos_reason, team_reason, f"name {name:.0f}", taken_reason)
        scored.append(
            Suggestion(p, name + pos + nhl + penalty, name, tuple(r for r in reasons if r))
        )
    scored.sort(key=lambda s: (-s.total, -s.name_score, s.candidate.name, s.candidate.player_id))
    return Suggestions(tuple(scored[:TOP]), max((s.name_score for s in scored), default=0.0))


def stale_hint(
    query: Query,
    others: Sequence[Outside],
    roster_best_name: float,
    aliases: Aliases = NO_ALIASES,
    *,
    any_team: bool = False,
) -> Outside | None:
    """The one player outside the roster the row names, if no roster name scores ``HINT_GATE``.

    Exact or normalized names only (nicknames, accents, aliases as in ``match``). When the
    row's team is known, only players on that canonical team count; with ``any_team``
    (the owner's tab: a sheet's team cell goes out of date), if nobody on it has the name,
    every player with the name counts. Zero or several hits (by player ID) give None: the
    hint must be plain.
    """
    if roster_best_name >= HINT_GATE:
        return None
    keys = frozenset().union(*(name_keys(n) for n in _names(query, aliases)))
    team = canonical_team(query.team)
    named: dict[str, Outside] = {}
    for o in others:
        if keys & name_keys(o.candidate.name):
            named.setdefault(o.candidate.player_id, o)
    hits = {
        pid: o
        for pid, o in named.items()
        if team is None or canonical_team(o.candidate.team) == team
    }
    if any_team and not hits:
        hits = named
    if len(hits) != 1:
        return None
    [hit] = hits.values()
    return hit
