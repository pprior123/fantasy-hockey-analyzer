"""The league salary sheet in the app (SPEC §4a): read, bind, match, report.

- ``read_league_sheet`` fetches and stores the **parsed** sheet only (the
  grid, with the GMs' contact details, is discarded by the parser).
- Each tab is bound once to a Yahoo team (``bind_tab``); ``suggest_bindings``
  proposes a team by roster-name overlap.
- Each sheet row is matched **within the bound team's roster** (roster
  scope, SPEC §6). Automatic matches are persisted like confirmed ones, so a
  row is never re-matched by name once bound (``tab_reports``).
- ``TabReport`` is the discrepancy report: Yahoo roster players missing
  from the tab, tab rows not on the Yahoo roster, and a tab payroll that
  differs from the sum of its matched counted rows.

The two bindings documents have competing writers (a page's automatic
matches, the owner's confirms, the writer's own rows, the arranger's
rebinds): each writer changes
only its own keys of the current entries, by a compare-and-set
(``update_document``; DECISIONS 2026-12-10), so none erases another's.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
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
TAB_BINDINGS = "tab_bindings"  # {"entries": {tab name: team_key}, "binding_rev", "arrange_consent"}
BINDING_REV = "binding_rev"  # +1 on every bind and unbind (plan tab-order §0.5)
ROW_BINDINGS = "row_bindings"  # {"entries": {tab name: {row key: {"player_id", "how"}}}}
MIN_OVERLAP = 0.5  # share of a tab's rows that must match a roster to suggest it


class LeagueSheetServiceError(ValueError):
    """An owner action that can't be applied (unknown tab or team)."""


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
    return await _entries(repo, TAB_BINDINGS)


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

    def forget(rows: dict[str, Any]) -> dict[str, Any] | None:
        # The tab's rows were matched against the old roster.
        return rows if rows.pop(tab, None) is not None else None

    def counted(doc: dict[str, Any] | None) -> dict[str, Any] | None:
        # binding_rev counts every bind and unbind, in the same compare-and-set, so a
        # competing writer can't lose an increment (plan tab-order §0.5).
        entries = bind(dict(doc["entries"]) if doc is not None else {})
        if entries is None:
            return None
        rev = int((doc or {}).get(BINDING_REV, 0)) + 1
        return {**(doc or {}), "entries": entries, BINDING_REV: rev}

    if await update_document(repo, COLLECTION, TAB_BINDINGS, counted):
        await _update_entries(repo, ROW_BINDINGS, forget)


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
        if bound is not None and bound["player_id"] in roster:
            matches.append(RowMatch(row, key, bound["player_id"], bound["how"], None))
        else:
            result = match(_query(row), pool, aliases=aliases, scope=Scope.ROSTER)
            if result.status is Status.MATCHED and result.player is not None:
                how = auto_how(result)
                matches.append(RowMatch(row, key, result.player.player_id, how, None))
            else:
                matches.append(RowMatch(row, key, None, None, result))
        pid = matches[-1].player_id
        if pid is not None:
            taken[pid] = taken.get(pid, 0) + 1
    # Two rows on one player: neither is trusted; both go to review, with that player.
    matches = [
        m
        if m.player_id is None or taken[m.player_id] == 1
        else RowMatch(m.row, m.key, None, None, _contested(roster[m.player_id]))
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
    )


def _contested(player: Player) -> MatchResult:
    [candidate] = candidates([player])
    return MatchResult(Status.AMBIGUOUS, candidates=(Scored(candidate, 100.0),))


async def tab_reports(
    repo: Repository, sheet: ParsedSheet, teams: Sequence[Team], aliases: Aliases
) -> list[TabReport]:
    """Every tab's report; new automatic row matches are persisted (bind once).

    The matches are made against the bindings as read (the snapshot). Each new
    one is saved only where the stored entry is still the snapshot's (absent
    counts): an entry another writer changed meanwhile (an owner's confirm, a
    move by the arranger) stands, and the next report re-matches that row."""
    tab_bindings = await load_tab_bindings(repo)
    row_bindings = await _entries(repo, ROW_BINDINGS)
    reports = match_reports(sheet, teams, aliases, tab_bindings, row_bindings)
    # (tab, row key) -> (the snapshot's entry, the new one)
    new: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}
    for report in reports:
        bound = row_bindings.get(report.tab.name, {})
        for m in report.rows:
            seen = bound.get(m.key)
            if m.player_id is not None and (seen or {}).get("player_id") != m.player_id:
                new[(report.tab.name, m.key)] = (seen, {"player_id": m.player_id, "how": m.how})

    def save(rows: dict[str, Any]) -> dict[str, Any] | None:
        kept = {k: e for k, (seen, e) in new.items() if rows.get(k[0], {}).get(k[1]) == seen}
        for (tab, key), entry in kept.items():  # each unchanged since the snapshot
            rows.setdefault(tab, {})[key] = entry
        return rows if kept else None

    if new:
        await _update_entries(repo, ROW_BINDINGS, save)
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
    row_bindings = await _entries(repo, ROW_BINDINGS)
    row_bindings[tab] = {k: {"player_id": b.player_id, "how": b.how} for k, b in rows.items()}
    return match_reports(sheet, teams, aliases, await load_tab_bindings(repo), row_bindings)


def match_reports(
    sheet: ParsedSheet,
    teams: Sequence[Team],
    aliases: Aliases,
    tab_bindings: Mapping[str, str],
    row_bindings: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> list[TabReport]:
    """Every tab's report against these bindings (pure; nothing is saved)."""
    by_key = {t.team_key: t for t in teams}
    return [
        match_tab(
            tab,
            by_key.get(tab_bindings.get(tab.name, "")),
            aliases,
            row_bindings.get(tab.name, {}),
            sheet.cap,
        )
        for tab in sheet.tabs
    ]


async def confirm_row(repo: Repository, tab: str, key: str, player_id: str) -> None:
    """The owner binds a sheet row to a roster player (match review)."""
    if tab not in await load_tab_bindings(repo):
        raise LeagueSheetServiceError(f"tab {tab!r} isn't bound to a team yet")

    def confirm(rows: dict[str, Any]) -> dict[str, Any]:
        rows.setdefault(tab, {})[key] = {"player_id": player_id, "how": "confirmed"}
        return rows

    await _update_entries(repo, ROW_BINDINGS, confirm)


async def bind_written_rows(repo: Repository, tab: str, rows: Mapping[str, str]) -> None:
    """Bind the rows the app itself wrote (row key -> player ID), so its own new rows
    are never re-matched by name (SPEC §4a "Writing")."""
    if not rows:
        return

    def bind(entries: dict[str, Any]) -> dict[str, Any]:
        bound = entries.setdefault(tab, {})
        for key, player_id in rows.items():
            bound[key] = {"player_id": player_id, "how": "written"}
        return entries

    await _update_entries(repo, ROW_BINDINGS, bind)


async def move_row_bindings(
    repo: Repository,
    tab: str,
    rebinds: Sequence[Rebind],
    seen: Mapping[str, Binding],
    hows: Mapping[str, str | None],
) -> tuple[str, ...]:
    """Move each rebind's binding from its old row key to its new one, all or none
    (plan tab-order §0.6), by one compare-and-set on the current entries.

    A rebind conflicts unless its destination key is unbound or bound to the same
    player, and its source key still holds ``seen``'s entry (the bindings the plan
    was made with; absent counts). A source the owner confirmed for the same player
    meanwhile is no conflict: the moved binding carries ``confirmed``. A rebind with
    no ``how`` stores ``hows``' (the plan's own match). On any conflict nothing is
    written, and the conflicting keys are returned: another writer's binding stands."""
    conflicts: list[str] = []

    def move(entries: dict[str, Any]) -> dict[str, Any] | None:
        conflicts.clear()  # each try starts again from the current entries
        bound = dict(entries.get(tab, {}))
        moves: list[tuple[Rebind, bool, str | None]] = []  # (rebind, source is his, how)
        for r in rebinds:
            source, dest = bound.get(r.old_key), bound.get(r.new_key)
            now = None if source is None else Binding(source["player_id"], source.get("how"))
            confirmed = now == Binding(r.player_id, "confirmed")
            if now != seen.get(r.old_key) and not confirmed:
                conflicts.append(r.old_key)
            if dest is not None and dest["player_id"] != r.player_id:
                conflicts.append(r.new_key)
            how = "confirmed" if confirmed else (r.how or hows.get(r.player_id))
            moves.append((r, now is not None and now.player_id == r.player_id, how))
        if conflicts:
            return None
        for r, his, _ in moves:
            if his:
                del bound[r.old_key]
        for r, _, how in moves:
            dest = bound.get(r.new_key)
            if dest is None or dest.get("how") != "confirmed":
                bound[r.new_key] = {"player_id": r.player_id, "how": how}
        entries[tab] = bound
        return entries

    if rebinds:
        await _update_entries(repo, ROW_BINDINGS, move)
    return tuple(conflicts)


async def load_row_bindings(repo: Repository, tab: str) -> dict[str, str]:
    """The stored player ID for each bound row key on this tab."""
    rows = (await _entries(repo, ROW_BINDINGS)).get(tab, {})
    return {key: entry["player_id"] for key, entry in rows.items()}


async def load_row_binding_entries(repo: Repository, tab: str) -> dict[str, Binding]:
    """The stored binding (player ID and how it was bound) for each row key on this tab."""
    rows = (await _entries(repo, ROW_BINDINGS)).get(tab, {})
    return {key: Binding(entry["player_id"], entry.get("how")) for key, entry in rows.items()}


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


async def _entries(repo: Repository, doc_id: str) -> dict[str, Any]:
    doc = await repo.get(COLLECTION, doc_id)
    return dict(doc["entries"]) if doc is not None else {}


async def _update_entries(
    repo: Repository, doc_id: str, change: Callable[[dict[str, Any]], dict[str, Any] | None]
) -> bool:
    """Change one bindings document's entries by a compare-and-set (``update_document``):
    ``change`` gets the current entries (a copy) and returns the new ones, or None
    for no write. True if it wrote."""

    def apply(doc: dict[str, Any] | None) -> dict[str, Any] | None:
        entries = change(dict(doc["entries"]) if doc is not None else {})
        return None if entries is None else {**(doc or {}), "entries": entries}

    return await update_document(repo, COLLECTION, doc_id, apply)
