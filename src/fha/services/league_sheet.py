"""The league salary sheet in the app (SPEC §4a): read, bind, match, report.

- ``read_league_sheet`` fetches and stores the **parsed** sheet only (the
  grid, with the GMs' contact details, is discarded by the parser).
- Each tab is bound once to a Yahoo team (``bind_tab``); ``suggest_bindings``
  proposes a team by roster-name overlap.
- Each sheet row is matched **within the bound team's roster** (roster
  scope, SPEC §6). Automatic matches are persisted like confirmed ones, so a
  row is never re-matched by name once bound (``tab_reports``), but a player
  is saved automatically at one key per tab only (plan tab-order §0.9).
- ``TabReport`` is the discrepancy report: Yahoo roster players missing
  from the tab, tab rows not on the Yahoo roster, and a tab payroll that
  differs from the sum of its matched counted rows.

The tab and row bindings are one document (plan tab-order §0.9, TO-F2a):
``{entries: {tab: team}, binding_rev, tab_rev: {tab: rev}, rows: {tab: {key:
entry}}, arrange_consent}``. ``bind_tab`` sets the tab's ``tab_rev`` and drops
its rows in the same update, so rows matched against an old roster never
outlive the binding. The rows have competing writers (a page's automatic
matches, the owner's confirms, the writer's own rows, the arranger's
rebinds): each changes only its own keys of the current rows, by a
compare-and-set (``update_document``; DECISIONS 2026-12-10), and only while
the tab is still bound to the team, at the ``tab_rev``, it was validated
under (``TabBinding``); otherwise it writes nothing.

Migration: a document without ``rows`` predates this layout. Readers then take
the rows from the old ``row_bindings`` document and every ``tab_rev`` reads as 0;
the first write copies them in. The old document is never written again.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from fha.domain.matcher import Aliases, MatchResult, Query, Scope, Scored, Status, match
from fha.domain.names import canonical_team
from fha.domain.sheet_arrange import Binding, Rebind
from fha.services.clock import Clock
from fha.services.documents import update_document
from fha.services.free_agents import auto_how, candidates, row_key
from fha.sources.league_sheet.models import ParsedSheet, ParsedTab, SheetRow
from fha.sources.league_sheet.source import LeagueSheetSource
from fha.sources.yahoo.models import Player, Team
from fha.storage.repository import Repository

COLLECTION = "league_sheet"
LATEST = "latest"  # {"read_at", "sheet"}
# {"entries": {tab: team_key}, "binding_rev", "tab_rev": {tab: rev},
#  "rows": {tab: {row key: {"player_id", "how"}}}, "arrange_consent"}
TAB_BINDINGS = "tab_bindings"
BINDING_REV = "binding_rev"  # +1 on every bind and unbind (plan tab-order §0.5)
TAB_REV = "tab_rev"  # each tab's binding_rev when it was last bound or unbound (§0.9)
ROWS = "rows"
# Bumped by every withdrawal of "Keep my tab in order": a consent save planned before
# a withdrawal never lands after it (plan tab-order §0.5, TO-R4 finding 1).
CONSENT_REV = "consent_rev"
CONSENT = "arrange_consent"  # consent to keep the tab in order (sheet_tidy, plan tab-order §0.5)
# Legacy, read only (before TO-F2a): {"entries": {tab: {row key: entry}}}
ROW_BINDINGS = "row_bindings"
MIN_OVERLAP = 0.5  # share of a tab's rows that must match a roster to suggest it


log = logging.getLogger(__name__)

BINDING_CHANGED = "the tab's binding changed: check it again"
ENTRY_CHANGED = "the row's match changed: check it again"
# The entry of a disputed row (``RowMatch.disputed``): it names nobody, so the row stays
# left whoever joins the roster, and it proves no drop (plan stale-row-salary §2.1).
DISPUTED = {"player_id": "", "how": "disputed"}


class LeagueSheetServiceError(ValueError):
    """An owner action that can't be applied (unknown tab or team)."""


@dataclass(frozen=True)
class TabBinding:
    """The binding a row writer was validated under: the tab's team and its ``tab_rev``."""

    team_key: str
    tab_rev: int


@dataclass(frozen=True)
class Bindings:
    """One read of the bindings document: the tab bindings, their ``tab_rev`` and the rows."""

    tabs: dict[str, str]
    tab_rev: dict[str, int]
    rows: dict[str, dict[str, Any]]
    consent_rev: int = 0  # the document's CONSENT_REV at this read
    consent: dict[str, Any] | None = None  # the document's CONSENT record at this read

    def binding(self, tab: str) -> TabBinding | None:
        team = self.tabs.get(tab)
        return None if team is None else TabBinding(team, self.tab_rev.get(tab, 0))

    def entries(self, tab: str) -> dict[str, Binding]:
        """The tab's row bindings (row key -> player ID and how it was bound)."""
        rows = self.rows.get(tab, {})
        return {key: Binding(e["player_id"], e.get("how")) for key, e in rows.items()}


# ---------------------------------------------------------------- the stored sheet


async def read_league_sheet(
    repo: Repository, source: LeagueSheetSource, clock: Clock
) -> ParsedSheet:
    """Read the sheet (live or an uploaded .xlsx) and store what was parsed."""
    sheet = await source.fetch()
    await repo.put(COLLECTION, LATEST, {"read_at": clock.now(), "sheet": encode_sheet(sheet)})
    return sheet


async def load_league_sheet(repo: Repository) -> tuple[ParsedSheet, float] | None:
    """The last sheet read and when, or None before the first read."""
    doc = await repo.get(COLLECTION, LATEST)
    if doc is None:
        return None
    return decode_sheet(doc["sheet"]), float(doc["read_at"])


def encode_sheet(sheet: ParsedSheet) -> dict[str, Any]:
    return {
        "cap": sheet.cap,
        "cap_source": sheet.cap_source,
        "other_tabs": list(sheet.other_tabs),
        "tabs": [
            {
                "name": t.name,
                "status": t.status,
                "reason": t.reason,
                "payroll": t.payroll,
                "cap": t.cap,
                "salary_column": t.salary_column,
                "payroll_formula": t.payroll_formula,
                "payroll_range": t.payroll_range,
                "sheet_id": t.sheet_id,
                "header_row": t.header_row,
                "name_column": t.name_column,
                "position_column": t.position_column,
                "team_column": t.team_column,
                "blank_rows": list(t.blank_rows),
                # Objects, not pairs: Firestore can't store a list in a list.
                "empty_ir_rows": [{"row": r, "label": label} for r, label in t.empty_ir_rows],
                "ir_block": list(t.ir_block) if t.ir_block else None,
                "rows": [
                    {
                        "row": r.row,
                        "name": r.name,
                        "position": r.position,
                        "team": r.team,
                        "salary": r.salary,
                        "counted": r.counted,
                        "ir": r.ir,
                        "has_formula": r.has_formula,
                        "negative_salary": r.negative_salary,
                    }
                    for r in t.rows
                ],
            }
            for t in sheet.tabs
        ],
    }


def decode_sheet(doc: Mapping[str, Any]) -> ParsedSheet:
    """A stored sheet back. A negative salary or cap reads as unknown, as the parser
    now reads it, so a sheet stored before that rule can't crash the screens. The
    writer's fields (SPEC §4a "Writing") default to None / () / False in a sheet
    stored before them; the sheet update then asks for a fresh read."""
    return ParsedSheet(
        cap=_amount(doc["cap"]),
        cap_source=doc["cap_source"],
        other_tabs=tuple(doc["other_tabs"]),
        tabs=tuple(
            ParsedTab(
                name=t["name"],
                status=t["status"],
                reason=t["reason"],
                payroll=_amount(t["payroll"]),
                cap=_amount(t["cap"]),
                salary_column=t["salary_column"],
                payroll_formula=t["payroll_formula"],
                payroll_range=t["payroll_range"],
                sheet_id=t.get("sheet_id"),
                header_row=t.get("header_row"),
                name_column=t.get("name_column"),
                position_column=t.get("position_column"),
                team_column=t.get("team_column"),
                blank_rows=tuple(t.get("blank_rows", ())),
                empty_ir_rows=tuple((e["row"], e["label"]) for e in t.get("empty_ir_rows", ())),
                ir_block=tuple(t["ir_block"]) if t.get("ir_block") else None,
                rows=tuple(
                    SheetRow(
                        r["row"],
                        r["name"],
                        r["position"],
                        r["team"],
                        _amount(r["salary"]),
                        r["counted"],
                        r["ir"],
                        r.get("has_formula", False),
                        r.get("negative_salary", False),
                    )
                    for r in t["rows"]
                ),
            )
            for t in doc["tabs"]
        ),
    )


def _amount(value: Any) -> Any:
    return None if isinstance(value, int | float) and value < 0 else value


# ---------------------------------------------------------------- tab <-> team


async def load_tab_bindings(repo: Repository) -> dict[str, str]:
    return (await load_bindings(repo)).tabs


async def load_bindings(repo: Repository) -> Bindings:
    """The bindings from one get (and, before the migration, the legacy rows)."""
    doc = await repo.get(COLLECTION, TAB_BINDINGS) or {}
    rows = doc[ROWS] if ROWS in doc else await _legacy_rows(repo)
    revs = doc.get(TAB_REV, {}) if ROWS in doc else {}
    return Bindings(
        dict(doc.get("entries", {})),
        {tab: int(rev) for tab, rev in revs.items()},
        {tab: dict(entries) for tab, entries in rows.items()},
        int(doc.get(CONSENT_REV, 0)),
        doc.get(CONSENT),
    )


def tab_rev(doc: Mapping[str, Any], tab: str) -> int:
    """The tab's ``tab_rev`` in a bindings document: 0 before the migration or the
    tab's first bind since."""
    return int(doc.get(TAB_REV, {}).get(tab, 0)) if ROWS in doc else 0


def holds(doc: Mapping[str, Any], tab: str, binding: TabBinding | None) -> bool:
    """The tab is still bound to ``binding``'s team at its ``tab_rev``."""
    return (
        binding is not None
        and doc.get("entries", {}).get(tab) == binding.team_key
        and tab_rev(doc, tab) == binding.tab_rev
    )


async def bind_tab(repo: Repository, tab: str, team_key: str | None) -> None:
    """Bind ``tab`` to a Yahoo team (``None`` unbinds). A team has at most one tab."""

    def bind(bindings: dict[str, Any]) -> dict[str, Any] | None:
        if bindings.get(tab) == team_key:
            return None  # unchanged: keep the tab's row bindings (the owner's confirmations)
        if team_key is None:
            bindings.pop(tab, None)
        else:
            for other, bound in bindings.items():
                if bound == team_key and other != tab:
                    raise LeagueSheetServiceError(f"that team is already bound to tab {other!r}")
            bindings[tab] = team_key
        return bindings

    def counted(doc: dict[str, Any], rows: dict[str, Any]) -> dict[str, Any] | None:
        # binding_rev counts every bind and unbind, in the same compare-and-set, so a
        # competing writer can't lose an increment (plan tab-order §0.5). The tab's
        # rows were matched against the old roster: they go in the same update (§0.9).
        entries = bind(dict(doc.get("entries", {})))
        if entries is None:
            return None
        rev = int(doc.get(BINDING_REV, 0)) + 1
        rows.pop(tab, None)
        revs = {**(doc.get(TAB_REV, {}) if ROWS in doc else {}), tab: rev}
        return {**doc, "entries": entries, BINDING_REV: rev, TAB_REV: revs, ROWS: rows}

    await _update_bindings(repo, counted)


def suggest_bindings(
    sheet: ParsedSheet, teams: Sequence[Team], aliases: Aliases
) -> dict[str, str | None]:
    """A team per tab by roster-name overlap, or None when no team is a clear fit.

    A team is suggested when it matches the most of the tab's rows, at least
    ``MIN_OVERLAP`` of them, and no other team matches as many; a team that
    would be suggested for two tabs is suggested for neither.
    """
    best: dict[str, str | None] = {}
    for tab in sheet.tabs:
        scores = sorted(
            ((_overlap(tab, t, aliases), t.team_key) for t in teams), key=lambda s: -s[0]
        )
        top = scores[0] if scores else (0, None)
        tied = len(scores) > 1 and scores[1][0] == top[0]
        enough = bool(tab.rows) and top[0] >= MIN_OVERLAP * len(tab.rows)
        best[tab.name] = top[1] if enough and not tied else None
    counts: dict[str, int] = {}
    for key in best.values():
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
    return {tab: key if key is None or counts[key] == 1 else None for tab, key in best.items()}


def _overlap(tab: ParsedTab, team: Team, aliases: Aliases) -> int:
    roster = candidates(e.player for e in team.roster)
    return sum(
        match(_query(r), roster, aliases=aliases, scope=Scope.ROSTER).status is Status.MATCHED
        for r in tab.rows
    )


# ---------------------------------------------------------------- rows <-> roster


@dataclass(frozen=True)
class RowMatch:
    row: SheetRow
    key: str
    player_id: str | None  # the bound roster player, or None
    how: str | None  # "auto:<step>", "confirmed"; None if unbound
    result: MatchResult | None  # the cascade's answer when the row isn't bound
    # The row's stored entry as read; None: it had none.
    stored: Mapping[str, Any] | None = field(default=None, compare=False)
    # The stored entry names a player who isn't on the tab's roster now (or nobody).
    left: bool = False
    # A left row of the owner's tab that the cascade gives to someone on the roster.
    disputed: bool = False


@dataclass(frozen=True)
class TabReport:
    """One tab against its bound Yahoo team: row matches and discrepancies (SPEC §4a)."""

    tab: ParsedTab
    team_key: str | None  # None: the tab isn't bound yet
    rows: tuple[RowMatch, ...]
    missing_from_tab: tuple[Player, ...]  # on the Yahoo roster, in no row
    not_on_roster: tuple[SheetRow, ...]  # rows matched to no roster player
    matched_counted_total: int  # the numeric salaries of matched counted rows
    summed_rows: int = 0  # how many salaries that total adds (for the rounding tolerance)
    sheet_cap: int | None = None  # the summary tab's cap
    unknown_teams: tuple[str, ...] = ()  # NHL team strings no code matches (SPEC §6)
    # Missing players in an IR / IR+ slot: still to be listed, but not counted (owner).
    in_ir_slot: frozenset[str] = frozenset()
    tab_rev: int = 0  # the tab's tab_rev in the bindings read the rows were matched with
    is_mine: bool = False  # the owner's tab: a left row there is never matched

    @property
    def binding(self) -> TabBinding | None:
        """The binding this report was made under (what a row writer must carry)."""
        return None if self.team_key is None else TabBinding(self.team_key, self.tab_rev)

    @property
    def payroll(self) -> int | None:
        """The team's official payroll; None if the tab is unrecognized or unbound (SPEC §5)."""
        return self.tab.payroll if self.team_key is not None and self.tab.status == "ok" else None

    @property
    def payroll_differs(self) -> bool:
        """The tab's PAYROLL isn't the sum of its matched counted rows. Each salary and
        the payroll are rounded to whole dollars separately (at most $0.50 each), so a
        difference within that is rounding, not a discrepancy."""
        if self.payroll is None:
            return False
        return abs(self.payroll - self.matched_counted_total) > (self.summed_rows + 1) / 2

    @property
    def cap_differs(self) -> bool:
        """The tab's CAP isn't the summary tab's cap (SPEC §4a)."""
        return (
            self.tab.cap is not None
            and self.sheet_cap is not None
            and self.tab.cap != self.sheet_cap
        )

    @property
    def has_discrepancies(self) -> bool:
        return bool(
            self.missing_from_tab or self.not_on_roster or self.payroll_differs or self.cap_differs
        )


def match_tab(
    tab: ParsedTab,
    team: Team | None,
    aliases: Aliases,
    bound_rows: Mapping[str, Mapping[str, str]],
    sheet_cap: int | None = None,
) -> TabReport:
    """Match ``tab``'s rows within ``team``'s roster (pure). Bound rows keep their player.

    An unbound tab, or an unrecognized one, reports no row discrepancies: there is
    nothing yet to compare (its status is the report).

    A **left** row's stored entry names a player who isn't on the roster now (plan
    stale-row-salary §2.1). On another tab the cascade re-matches it by name. On the
    owner's tab it is never matched, since the salary is the old player's: a row the
    cascade gives to someone, or offers candidates for, is **disputed** (REVIEW with
    those candidates, taking no player); any other stays unmatched, a drop.
    """
    unknown = tuple(sorted({r.team for r in tab.rows if r.team and canonical_team(r.team) is None}))
    if team is None or tab.status != "ok":
        idle = tuple(RowMatch(r, _key(r), None, None, None) for r in tab.rows)
        return TabReport(
            tab, None if team is None else team.team_key, idle, (), (), 0, 0, sheet_cap, unknown
        )
    roster = {e.player.player_id: e.player for e in team.roster}
    ir = {e.player.player_id for e in team.roster if e.in_ir_slot}
    pool = candidates(roster.values())
    matches: list[RowMatch] = []
    taken: dict[str, int] = {}
    for row in tab.rows:
        key = _key(row)
        bound = bound_rows.get(key)
        if bound is not None and bound["player_id"] and bound["player_id"] in roster:
            matches.append(RowMatch(row, key, bound["player_id"], bound["how"], None, bound))
        else:
            left = bound is not None
            result = match(_query(row), pool, aliases=aliases, scope=Scope.ROSTER)
            if left and team.is_mine:
                disputed = result.status is not Status.UNMATCHED
                if disputed:
                    result = _disputed(result)
                matches.append(RowMatch(row, key, None, None, result, bound, left, disputed))
            elif result.status is Status.MATCHED and result.player is not None:
                how = auto_how(result)
                matches.append(RowMatch(row, key, result.player.player_id, how, None, bound, left))
            else:
                matches.append(RowMatch(row, key, None, None, result, bound, left))
        pid = matches[-1].player_id
        if pid is not None:
            taken[pid] = taken.get(pid, 0) + 1
    # Two rows on one player: neither is trusted; both go to review, with that player.
    matches = [
        m
        if m.player_id is None or taken[m.player_id] == 1
        else replace(m, player_id=None, how=None, result=_contested(roster[m.player_id]))
        for m in matches
    ]
    matched_ids = {m.player_id for m in matches if m.player_id is not None}
    missing = tuple(p for pid, p in roster.items() if pid not in matched_ids)
    summed = [
        m.row.salary for m in matches if m.player_id and m.row.counted and m.row.salary is not None
    ]
    return TabReport(
        tab=tab,
        team_key=team.team_key,
        rows=tuple(matches),
        missing_from_tab=missing,
        not_on_roster=tuple(m.row for m in matches if m.player_id is None),
        matched_counted_total=sum(summed),
        summed_rows=len(summed),
        sheet_cap=sheet_cap,
        unknown_teams=unknown,
        in_ir_slot=frozenset(p.player_id for p in missing if p.player_id in ir),
        is_mine=team.is_mine,
    )


def _disputed(result: MatchResult) -> MatchResult:
    """The cascade's answer for a left row, as candidates only."""
    found = (Scored(result.player, 100.0),) if result.player is not None else result.candidates
    return MatchResult(Status.REVIEW, candidates=found)


def _contested(player: Player) -> MatchResult:
    [candidate] = candidates([player])
    return MatchResult(Status.AMBIGUOUS, candidates=(Scored(candidate, 100.0),))


async def tab_reports(
    repo: Repository,
    sheet: ParsedSheet,
    teams: Sequence[Team],
    aliases: Aliases,
    *,
    save_disputes: bool = False,
) -> list[TabReport]:
    """Every tab's report; new automatic row matches are persisted (bind once).

    The matches are made against the bindings as read (the snapshot), read after
    ``sheet``. Each new one is saved only where the stored entry is still the
    snapshot's (absent counts): an entry another writer changed meanwhile (an
    owner's confirm, a move by the arranger) stands, and the next report
    re-matches that row. An automatic save binds a player once per tab (plan
    tab-order §0.9): no key is saved for a player the current rows already bind
    at another key of that tab, so a page matching an old stored sheet can't
    restore a key the arranger moved. When such a save is suppressed and the
    row's key holds another player, that entry is deleted in the same update: it
    no longer names the row's player, so it must not prove a drop later.

    A disputed row's entry (the owner's tab) becomes ``DISPUTED``, which names nobody,
    under the same conditions. That save has no "bound elsewhere" test: several rows
    of a tab may be disputed. Only with ``save_disputes``, for a caller that has just read
    both the roster and the sheet: a page's cached roster can be older than a row the app
    has just added. Without it the report still says disputed and nothing is saved."""
    snapshot = await load_bindings(repo)
    reports = match_reports(
        sheet, teams, aliases, snapshot.tabs, snapshot.rows, tab_revs=snapshot.tab_rev
    )
    # (tab, row key) -> (the snapshot's entry, the new one)
    new: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}
    bound_at: dict[str, TabBinding | None] = {}
    for report in reports:
        bound = snapshot.rows.get(report.tab.name, {})
        bound_at[report.tab.name] = report.binding
        for m in report.rows:
            seen = bound.get(m.key)
            if m.disputed:
                if save_disputes and seen != DISPUTED:
                    new[(report.tab.name, m.key)] = (seen, dict(DISPUTED))
            elif m.player_id is not None and (seen or {}).get("player_id") != m.player_id:
                new[(report.tab.name, m.key)] = (seen, {"player_id": m.player_id, "how": m.how})

    def save(doc: dict[str, Any], rows: dict[str, Any]) -> dict[str, Any] | None:
        # each only while its tab keeps the snapshot's binding and the entry is unchanged
        changed = False
        for (tab, key), (seen, entry) in new.items():
            current = rows.get(tab, {})
            if not holds(doc, tab, bound_at[tab]) or current.get(key) != seen:
                continue
            if entry == DISPUTED:
                rows[tab] = {**current, key: entry}
                changed = True
                continue
            elsewhere = any(
                k != key and e["player_id"] == entry["player_id"] for k, e in current.items()
            )
            if not elsewhere:
                rows[tab] = {**current, key: entry}
            elif seen is not None:  # held another player: it no longer names this row's
                rows[tab] = {k: e for k, e in current.items() if k != key}
            else:
                continue
            changed = True
        return {**doc, ROWS: rows} if changed else None

    if new:
        await _update_bindings(repo, save)
    return reports


async def unsaved_tab_reports(
    repo: Repository,
    sheet: ParsedSheet,
    teams: Sequence[Team],
    aliases: Aliases,
    *,
    tab: str,
    rows: Mapping[str, Binding],
) -> list[TabReport]:
    """Every tab's report as ``tab_reports`` makes it, persisting nothing: ``tab``'s
    stored row bindings are replaced, in memory only, by ``rows`` (the arrange
    read-back's bindings with its rebinds applied; plan tab-order §0.6)."""
    snapshot = await load_bindings(repo)
    row_bindings = dict(snapshot.rows)
    row_bindings[tab] = {k: {"player_id": b.player_id, "how": b.how} for k, b in rows.items()}
    return match_reports(
        sheet, teams, aliases, snapshot.tabs, row_bindings, tab_revs=snapshot.tab_rev
    )


def match_reports(
    sheet: ParsedSheet,
    teams: Sequence[Team],
    aliases: Aliases,
    tab_bindings: Mapping[str, str],
    row_bindings: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    tab_revs: Mapping[str, int] | None = None,
) -> list[TabReport]:
    """Every tab's report against these bindings (pure; nothing is saved). Each
    report carries its tab's ``tab_rev`` from ``tab_revs`` (missing reads 0)."""
    by_key = {t.team_key: t for t in teams}
    revs = tab_revs or {}
    return [
        replace(
            match_tab(
                tab,
                by_key.get(tab_bindings.get(tab.name, "")),
                aliases,
                row_bindings.get(tab.name, {}),
                sheet.cap,
            ),
            tab_rev=revs.get(tab.name, 0),
        )
        for tab in sheet.tabs
    ]


async def confirm_row(
    repo: Repository,
    tab: str,
    key: str,
    player_id: str,
    binding: TabBinding | None,
    seen: Mapping[str, Any] | None,
) -> None:
    """The owner binds a sheet row to a roster player (match review). ``binding`` is
    the one the owner's report was validated under, never a fresh read: if the tab
    is no longer bound to it, nothing is written (``LeagueSheetServiceError``). Nor is
    it when the row's stored entry is no longer ``seen``, the one that report was made
    with (``RowMatch.stored``; None: it had none)."""
    if binding is None:
        raise LeagueSheetServiceError(f"tab {tab!r} isn't bound to a team yet")

    def confirm(doc: dict[str, Any], rows: dict[str, Any]) -> dict[str, Any]:
        if not holds(doc, tab, binding):
            raise LeagueSheetServiceError(BINDING_CHANGED)
        if rows.get(tab, {}).get(key) != seen:
            raise LeagueSheetServiceError(ENTRY_CHANGED)
        rows[tab] = {**rows.get(tab, {}), key: {"player_id": player_id, "how": "confirmed"}}
        return {**doc, ROWS: rows}

    await _update_bindings(repo, confirm)


async def bind_written_rows(
    repo: Repository, tab: str, rows: Mapping[str, str], binding: TabBinding | None
) -> bool:
    """Bind the rows the app itself wrote (row key -> player ID), so its own new rows
    are never re-matched by name (SPEC §4a "Writing"), only while the tab keeps
    ``binding`` (the sync's planning binding). False if it no longer does: nothing
    is bound, and the next page matches those rows by name."""
    if not rows:
        return True
    held = True

    def bind(doc: dict[str, Any], entries: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal held
        held = holds(doc, tab, binding)
        if not held:
            return None
        bound = dict(entries.get(tab, {}))
        for key, player_id in rows.items():
            bound[key] = {"player_id": player_id, "how": "written"}
        entries[tab] = bound
        return {**doc, ROWS: entries}

    await _update_bindings(repo, bind)
    if not held:
        log.warning("sheet update: written rows not bound, the tab's binding changed")
    return held


BindingsChange = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class _Move:
    rebind: Rebind
    his: bool  # the source key's entry now names the player
    how: str | None  # what the new key stores


def _check_rebinds(
    bound: Mapping[str, Mapping[str, Any]],
    rebinds: Sequence[Rebind],
    seen: Mapping[str, Binding],
    hows: Mapping[str, str | None],
    finals: Mapping[str, str],
) -> tuple[list[_Move], list[str]]:
    """The rebinds against the tab's current entries (pure): the moves to make, and the
    keys that conflict (``move_row_bindings``' rule, which the arrange's last check
    before sending shares)."""
    conflicts: list[str] = []
    moves: list[_Move] = []
    for r in rebinds:
        now = _binding(bound.get(r.old_key))
        dest = bound.get(r.new_key)
        confirmed = now == Binding(r.player_id, "confirmed")
        if now != seen.get(r.old_key) and not confirmed:
            conflicts.append(r.old_key)
        if dest is not None and dest["player_id"] != r.player_id:
            conflicts.append(r.new_key)
        how = "confirmed" if confirmed else (r.how or hows.get(r.player_id))
        moves.append(_Move(r, now is not None and now.player_id == r.player_id, how))
    stores = {m.rebind.new_key: Binding(m.rebind.player_id, m.how) for m in moves}
    for key, player_id in finals.items():
        now = _binding(bound.get(key))
        allowed = [seen.get(key), Binding(player_id, "confirmed")]
        allowed += [stores[key]] if key in stores else []
        if now not in allowed:
            conflicts.append(key)
    return moves, conflicts


async def rebinds_hold(
    repo: Repository,
    tab: str,
    rebinds: Sequence[Rebind],
    seen: Mapping[str, Binding],
    hows: Mapping[str, str | None],
    binding: TabBinding | None,
    finals: Mapping[str, str],
) -> bool:
    """Whether ``move_row_bindings`` would find no conflict now: the tab still has
    ``binding`` and no row's entry changed under the plan. One read, nothing written."""
    now = await load_bindings(repo)
    if binding is None or now.binding(tab) != binding:
        return False
    return not _check_rebinds(now.rows.get(tab, {}), rebinds, seen, hows, finals)[1]


async def move_row_bindings(
    repo: Repository,
    tab: str,
    rebinds: Sequence[Rebind],
    seen: Mapping[str, Binding],
    hows: Mapping[str, str | None],
    binding: TabBinding | None,
    *,
    finals: Mapping[str, str] | None = None,
    also: BindingsChange | None = None,
) -> tuple[str, ...]:
    """Move each rebind's binding from its old row key to its new one, all or none
    (plan tab-order §0.6), by one compare-and-set on the current entries, after
    checking every final key (§0.9, F2). It runs even with no rebinds.

    ``seen`` is the arrange's one snapshot of the tab's bindings; ``finals`` maps
    each matched player's final row key to the planned player. A rebind conflicts
    unless its destination key is unbound or bound to the same player, and its
    source key still holds ``seen``'s entry (absent counts). A source the owner
    confirmed for the same player meanwhile is no conflict: the moved binding
    carries ``confirmed``. A rebind with no ``how`` stores ``hows``' (the plan's own
    match). A final key conflicts unless its entry is still ``seen``'s (absent
    counts), the one its rebind stores, or the planned player ``confirmed``.
    ``also`` changes the document in the same update (consent), only when nothing
    conflicts. On any conflict nothing is written, and the conflicting keys are
    returned: another writer's binding stands. A tab no longer bound to ``binding``
    (the snapshot's) conflicts on every rebind and final key (on the tab's name
    when there are none)."""
    conflicts: list[str] = []
    finals = finals or {}

    def move(doc: dict[str, Any], entries: dict[str, Any]) -> dict[str, Any] | None:
        conflicts.clear()  # each try starts again from the current entries
        if not holds(doc, tab, binding):
            keys = [k for r in rebinds for k in (r.old_key, r.new_key)] + list(finals)
            conflicts.extend(keys or [tab])
            return None
        bound = dict(entries.get(tab, {}))
        moves, found = _check_rebinds(bound, rebinds, seen, hows, finals)
        conflicts.extend(found)
        if conflicts:
            return None
        if not rebinds and also is None:
            return None  # checked; nothing to write
        for m in moves:
            if m.his:
                del bound[m.rebind.old_key]
        for m in moves:
            dest = bound.get(m.rebind.new_key)
            if dest is None or dest.get("how") != "confirmed":
                bound[m.rebind.new_key] = {"player_id": m.rebind.player_id, "how": m.how}
        entries[tab] = bound
        changed = {**doc, ROWS: entries}
        return changed if also is None else also(changed)

    await _update_bindings(repo, move)
    return tuple(dict.fromkeys(conflicts))


def _binding(entry: Mapping[str, Any] | None) -> Binding | None:
    return None if entry is None else Binding(entry["player_id"], entry.get("how"))


async def load_row_bindings(repo: Repository, tab: str) -> dict[str, str]:
    """The stored player ID for each bound row key on this tab. A disputed row's entry
    names nobody and is left out: it proves no drop."""
    rows = (await load_bindings(repo)).rows.get(tab, {})
    return {key: entry["player_id"] for key, entry in rows.items() if entry["player_id"]}


# ---------------------------------------------------------------- salaries for the app


@dataclass(frozen=True)
class RosteredSalary:
    aav: int | None  # None: the sheet cell had no number
    counted: bool  # in the PAYROLL range (False: an IR row, not counted)
    tab: str


def rostered_salaries(reports: Iterable[TabReport]) -> dict[str, RosteredSalary]:
    """Cap hits of matched sheet rows by Yahoo player ID (the sheet wins, SPEC §4)."""
    return {
        m.player_id: RosteredSalary(m.row.salary, m.row.counted, r.tab.name)
        for r in reports
        if r.team_key is not None
        for m in r.rows
        if m.player_id is not None
    }


def payrolls(reports: Iterable[TabReport]) -> dict[str, int | None]:
    """Official payroll by team key, for bound tabs (None if the tab is unrecognized)."""
    return {r.team_key: r.payroll for r in reports if r.team_key is not None}


def _key(row: SheetRow) -> str:
    return row_key(row.name, row.position)


def _query(row: SheetRow) -> Query:
    return Query(row.name, row.team or None, row.position or None)


async def _legacy_rows(repo: Repository) -> dict[str, Any]:
    doc = await repo.get(COLLECTION, ROW_BINDINGS)
    return dict(doc["entries"]) if doc is not None else {}


class _UnmigratedError(Exception):
    """The bindings document has no ``rows`` yet and the legacy rows are unread."""


async def _update_bindings(
    repo: Repository,
    change: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None],
) -> bool:
    """Change the bindings document by a compare-and-set (``update_document``).
    ``change`` gets the current document (``{}`` if none) and its rows (a copy,
    the legacy document's entries while ``rows`` is absent: the migration) and
    returns the new document, or None for no write. It may raise to refuse:
    nothing is written. True if it wrote.

    The legacy document is read only when an attempt meets a document without
    ``rows``; a retry that finds ``rows`` (another writer migrated meanwhile)
    ignores it. So once migrated, the legacy document is no dependency (TO-R2
    finding 2)."""
    legacy: dict[str, Any] | None = None

    def apply(doc: dict[str, Any] | None) -> dict[str, Any] | None:
        doc = doc or {}
        if ROWS in doc:
            rows = dict(doc[ROWS])
        elif legacy is None:
            raise _UnmigratedError
        else:
            rows = copy.deepcopy(legacy)
        return change(doc, rows)

    try:
        return await update_document(repo, COLLECTION, TAB_BINDINGS, apply)
    except _UnmigratedError:
        legacy = await _legacy_rows(repo)
    return await update_document(repo, COLLECTION, TAB_BINDINGS, apply)
