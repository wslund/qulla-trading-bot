"""U2B-FREE-3C-2a: read-only inventory of local daily price series as evidence about
instrument intervals.

A stored price series proves one thing: on these trading dates the provider had a bar for
this symbol. It does not say when the company listed, which instrument stood behind the
symbol before our first bar, or that the symbol traded on dates between two bars. Everything
here is therefore graded, never asserted:

``left_censored``      the first stored bar sits at (or within ``tolerance_sessions`` of) the
                       start we asked for, or at the provider's assumed history floor – the
                       series says nothing about when trading began.
``provider_first_bar`` the provider returned nothing for more than ``tolerance_sessions``
                       sessions after the requested start. Claim (verbatim in the report):
                       first available provider bar within the examined interval, not a
                       verified first trading day or IPO date.
``unusable``           identity not exact/verified, possible ticker reuse, quality FAIL,
                       wrong or unknown price basis, metadata not matching the stored bars,
                       too few bars, mixed series.

Identity follows D-025 (``UniverseModel.identify_series``) and must be ``exact``; ticker reuse
is checked against *every* Massive observation handed in (inactive rows included), not only
the filtered model. ``fetched_at`` (our knowledge time, from the fetch history) is carried
separately from the bar dates (market time). Nothing here reads the network, changes a
model, a listing or a ticker span, and the aggregated ``EvidenceReport`` carries no symbol,
instrument id, FIGI, CIK or price row. The history floor is an unverified assumption and can
only ever downgrade a grade to ``left_censored``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from tradingbot.data.quality import FAIL, WARN, check_quality, trading_sessions
from tradingbot.data.schema import AS_TRADED, PRICE_BASES
from tradingbot.data.store import ParquetStore
from tradingbot.data.universe_massive import InstrumentObservation, MassiveInventory
from tradingbot.data.universe_model import (
    EXACT,
    AmbiguousOwnerError,
    MixedSeriesError,
    SeriesIdentity,
    SeriesIdentityError,
    UniverseModel,
)

BAR_EVIDENCE_VERSION = "1"
LEFT_CENSORED, PROVIDER_FIRST_BAR, UNUSABLE = "left_censored", "provider_first_bar", "unusable"
GRADES = (LEFT_CENSORED, PROVIDER_FIRST_BAR, UNUSABLE)
PROVIDER_FIRST_BAR_CLAIM = (
    "first available provider bar within the examined interval; "
    "not a verified first trading day or IPO date"
)
LEFT_CENSORED_CLAIM = (
    "series starts at the edge of the examined interval; nothing is known about its start"
)
UNUSABLE_CLAIM = "no evidence: see reasons"
# Assumed first date of the provider's daily history. Unverified: never promotes a grade, it
# only turns a first bar at the floor into left_censored.
HISTORY_FLOOR: dict[str, date] = {"alpaca": date(2016, 1, 4)}
HISTORY_FLOOR_STATUS = "unverified"
DEFAULT_CALENDAR = "XNYS"
_FETCH_LINE = re.compile(r"^(\S+)\.\.(\S+) fetched (\S+) rows=(\d+)")


class BarEvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class EvidencePolicy:
    tolerance_sessions: int = 5  # censoring tolerance at the requested start / history floor
    min_bars: int = 20
    required_price_basis: str = AS_TRADED
    required_provider_version: str | None = None  # None: not enforced (meta keeps only latest)
    calendar: str = DEFAULT_CALENDAR
    history_floor: date | None = None  # None: HISTORY_FLOOR[source] if any

    def to_dict(self) -> dict:
        d = asdict(self)
        d["history_floor"] = self.history_floor.isoformat() if self.history_floor else None
        return d


# --- stage 1: metadata inventory (no bars read) -------------------------------------------------


@dataclass(frozen=True)
class LocalSeriesFacts:
    """What ``<symbol>.meta.json`` says about a stored series – nothing read from the bars."""

    source: str
    symbol: str
    requested_start: date | None
    requested_end: date | None
    actual_start: date | None
    actual_end: date | None
    rows: int
    fetched_at_first: datetime | None  # knowledge time of the oldest fetch in the history
    fetched_at_last: datetime | None  # knowledge time of the newest fetch (= meta.fetched_at)
    fetch_count: int
    provider_version: str
    adjustment_method: str
    quality_status_meta: str
    quality_issue_count_meta: int
    schema_version: str
    write_modes: tuple[str, ...]


def _d(v) -> date | None:
    return None if v in (None, "") else date.fromisoformat(str(v)[:10])


def _dt(v) -> datetime | None:
    return None if v in (None, "") else datetime.fromisoformat(str(v))


def series_facts(store: ParquetStore, source: str, symbol: str) -> LocalSeriesFacts:
    m = store.read_meta(source, symbol)
    hist = [str(h) for h in m.get("fetch_history", [])]
    stamps, modes = [], []
    for line in hist:
        mt = _FETCH_LINE.match(line)
        if mt:
            stamps.append(_dt(mt.group(3)))
        mm = re.search(r"mode=(\w+)", line)
        if mm:
            modes.append(mm.group(1))
    last = _dt(m.get("fetched_at"))
    first = min(s for s in stamps if s) if any(stamps) else last
    return LocalSeriesFacts(
        source=str(m.get("source", source)),
        symbol=symbol,
        requested_start=_d(m.get("requested_start")),
        requested_end=_d(m.get("requested_end")),
        actual_start=_d(m.get("actual_start")),
        actual_end=_d(m.get("actual_end")),
        rows=int(m.get("rows") or 0),
        fetched_at_first=first,
        fetched_at_last=last,
        fetch_count=max(len(hist), 1 if last else 0),
        provider_version=str(m.get("provider_version", "")),
        adjustment_method=str(m.get("adjustment_method", "")),
        quality_status_meta=str(m.get("quality_status", "UNKNOWN")),
        quality_issue_count_meta=len(m.get("quality_issues", []) or []),
        schema_version=str(m.get("schema_version", "")),
        write_modes=tuple(sorted(set(modes))),
    )


def inventory_local_series(store: ParquetStore, source: str) -> list[LocalSeriesFacts]:
    """Every stored daily series of ``source`` that has metadata, from metadata alone."""
    out = []
    for sym in store.list_tickers(source):
        if store.meta_path(source, sym).exists():
            out.append(series_facts(store, source, sym))
    return out


# --- stage 2: evidence per series (bars read, model consulted) ---------------------------------


@dataclass(frozen=True)
class FirstBarEvidence:
    source: str
    symbol: str
    grade: str
    claim: str
    reasons: tuple[str, ...]  # why unusable (empty otherwise)
    flags: tuple[str, ...]  # observations that do not change the grade
    instrument_id: str | None
    identity_method: str | None
    identity_confidence: str | None
    owners_seen: int
    unowned_bars: int
    requested_start: date | None
    requested_end: date | None
    fetched_at_first: datetime | None
    fetched_at_last: datetime | None
    first_bar: date | None
    last_bar: date | None
    bars: int
    sessions_expected: int  # exchange sessions in [first_bar, last_bar]
    sessions_missing: int
    gap_before_first_sessions: int | None  # sessions in [requested_start, first_bar)
    gap_after_last_sessions: int | None  # sessions in (last_bar, requested_end]
    left_censored: bool
    right_censored: bool  # reported only; the right edge is judged in 3C-2b
    history_floor: date | None
    history_floor_status: str
    history_floor_hit: bool
    price_basis: str | None
    provider_version: str
    quality_status_meta: str
    quality_status: str  # re-checked on the stored bars
    quality_issue_count: int
    zero_volume_bars: int
    reuse_risk: bool

    def to_dict(self) -> dict:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, datetime | date):
                d[k] = v.isoformat()
        d["reasons"], d["flags"] = list(self.reasons), list(self.flags)
        return d


def _sessions(calendar: str, lo: date, hi: date) -> int:
    return 0 if hi < lo else len(trading_sessions(calendar, lo, hi))


def exact_identifier(model: UniverseModel, instrument_id: str) -> bool:
    return any(
        i.instrument_id == instrument_id and i.match_confidence == EXACT for i in model.identifiers
    )


def reuse_observations(
    symbol: str,
    instrument_id: str,
    first_bar: date,
    inventories: Iterable[MassiveInventory],
) -> list[InstrumentObservation]:
    """Observations that put ``symbol`` on another instrument that could overlap the series.

    An inactive row whose delisting date is known, unambiguous and before ``first_bar`` is the
    only kind that is cleared: that owner was gone before our bars. Everything else – active
    rows, rows without a delisting date, dates with uncertainty, surrogate ids – is a risk."""
    out = []
    for inv in inventories:
        for o in inv.observations:
            if o.ticker != symbol or o.instrument_id == instrument_id:
                continue
            cleared = (
                not o.active
                and o.delisted_date is not None
                and o.delisted_uncertainty is None
                and o.delisted_date < first_bar
            )
            if not cleared:
                out.append(o)
    return out


def _identify(
    model: UniverseModel | None, symbol: str, dates: list[date]
) -> tuple[SeriesIdentity | None, list[str]]:
    if model is None:
        return None, ["identity_unverified"]
    try:
        ident = model.identify_series(symbol, dates)
    except MixedSeriesError:
        return None, ["identity_mixed_series"]
    except AmbiguousOwnerError:
        return None, ["identity_ambiguous_owner"]
    except SeriesIdentityError:
        return None, ["identity_unresolved"]
    if not exact_identifier(model, ident.instrument_id):
        return ident, ["identity_not_exact"]
    return ident, []


def first_bar_evidence(
    store: ParquetStore,
    facts: LocalSeriesFacts,
    *,
    model: UniverseModel | None,
    inventories: Iterable[MassiveInventory] = (),
    policy: EvidencePolicy | None = None,
) -> FirstBarEvidence:
    """Grade one stored series. Reads the bars, re-checks quality, resolves identity."""
    policy = policy or EvidencePolicy()
    src, sym = facts.source, facts.symbol
    reasons: list[str] = []
    flags: list[str] = []
    floor = policy.history_floor or HISTORY_FLOOR.get(src)
    base = dict(
        source=src,
        symbol=sym,
        instrument_id=None,
        identity_method=None,
        identity_confidence=None,
        owners_seen=0,
        unowned_bars=0,
        requested_start=facts.requested_start,
        requested_end=facts.requested_end,
        fetched_at_first=facts.fetched_at_first,
        fetched_at_last=facts.fetched_at_last,
        first_bar=None,
        last_bar=None,
        bars=0,
        sessions_expected=0,
        sessions_missing=0,
        gap_before_first_sessions=None,
        gap_after_last_sessions=None,
        left_censored=False,
        right_censored=False,
        history_floor=floor,
        history_floor_status=HISTORY_FLOOR_STATUS,
        history_floor_hit=False,
        price_basis=None,
        provider_version=facts.provider_version,
        quality_status_meta=facts.quality_status_meta,
        quality_status="UNKNOWN",
        quality_issue_count=facts.quality_issue_count_meta,
        zero_volume_bars=0,
        reuse_risk=False,
    )

    def unusable(extra: list[str]) -> FirstBarEvidence:
        rs = tuple(dict.fromkeys(reasons + extra))
        return FirstBarEvidence(
            grade=UNUSABLE, claim=UNUSABLE_CLAIM, reasons=rs, flags=tuple(flags), **base
        )

    try:
        df = store.read_processed(src, sym)
    except ValueError:
        return unusable(["unknown_price_basis"])
    if df.empty:
        return unusable(["empty_series"])
    bar_dates = sorted({pd.Timestamp(v).date() for v in df["date"]})
    first_bar, last_bar = bar_dates[0], bar_dates[-1]
    base.update(first_bar=first_bar, last_bar=last_bar, bars=len(bar_dates))
    if "volume" in df.columns:
        vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
        base["zero_volume_bars"] = int((vol <= 0).sum())
        if base["zero_volume_bars"]:
            flags.append("zero_volume_bars")
        if float(vol.iloc[0]) <= 0:
            flags.append("first_bar_zero_volume")

    # Stored bars against metadata: the meta is a claim, the bars are the fact.
    if facts.actual_start != first_bar or facts.actual_end != last_bar or facts.rows != len(df):
        reasons.append("meta_mismatch")
    if len(bar_dates) != len(df):
        reasons.append("duplicate_dates")

    bases = {str(v) for v in df["price_basis"].dropna().unique()}
    sources = {str(v) for v in df["source"].dropna().unique()} if "source" in df else set()
    if len(bases) > 1 or len(sources) > 1:
        reasons.append("mixed_series")
    pb = next(iter(bases)) if len(bases) == 1 else None
    base["price_basis"] = pb
    if pb not in PRICE_BASES:
        reasons.append("unknown_price_basis")
    elif pb != policy.required_price_basis:
        reasons.append("price_basis_not_as_traded")
    if (
        policy.required_provider_version is not None
        and facts.provider_version != policy.required_provider_version
    ):
        reasons.append("provider_version_mismatch")
    if facts.fetched_at_last is None:
        reasons.append("fetched_at_missing")

    rep = check_quality(df, calendar=policy.calendar)
    base["quality_status"] = rep.status
    base["quality_issue_count"] = len(rep.issues)
    if rep.status == FAIL or facts.quality_status_meta == FAIL:
        reasons.append("quality_fail")
    elif rep.status == WARN or facts.quality_status_meta == WARN:
        flags.append("quality_warn")
    if rep.status != facts.quality_status_meta:
        flags.append("quality_status_changed")
    if len(bar_dates) < policy.min_bars:
        reasons.append("too_few_bars")

    cal = policy.calendar
    expected = _sessions(cal, first_bar, last_bar)
    base["sessions_expected"] = expected
    base["sessions_missing"] = max(expected - len(bar_dates), 0)
    if base["sessions_missing"]:
        flags.append("sessions_missing")  # reported, never read as a delisting or a halt
    rs, re_ = facts.requested_start, facts.requested_end
    if rs is None or re_ is None:
        reasons.append("requested_range_missing")
    else:
        gap_before = _sessions(cal, rs, first_bar - timedelta(days=1))
        base["gap_before_first_sessions"] = gap_before
        base["left_censored"] = gap_before <= policy.tolerance_sessions
        if first_bar < rs:
            flags.append("bars_before_requested_start")
        gap_after = _sessions(cal, last_bar + timedelta(days=1), re_)
        base["gap_after_last_sessions"] = gap_after
        base["right_censored"] = gap_after <= policy.tolerance_sessions
    if floor is not None and first_bar >= floor:
        if _sessions(cal, floor, first_bar - timedelta(days=1)) <= policy.tolerance_sessions:
            base["history_floor_hit"] = True
            base["left_censored"] = True
            flags.append("history_floor_hit")
    elif floor is not None:
        flags.append("bars_before_history_floor")  # the assumption is wrong for this series

    ident, id_reasons = _identify(model, sym, bar_dates)
    reasons.extend(id_reasons)
    if ident is not None:
        base.update(
            instrument_id=ident.instrument_id,
            identity_method=ident.method,
            identity_confidence=EXACT if not id_reasons else None,
            owners_seen=len(ident.owners_seen),
            unowned_bars=ident.unowned_dates,
        )
        if ident.unowned_dates:
            flags.append("unowned_bars")
        risky = reuse_observations(sym, ident.instrument_id, first_bar, inventories)
        if risky:
            base["reuse_risk"] = True
            reasons.append("ticker_reuse_risk")

    if reasons:
        return unusable([])
    grade = LEFT_CENSORED if base["left_censored"] else PROVIDER_FIRST_BAR
    claim = LEFT_CENSORED_CLAIM if grade == LEFT_CENSORED else PROVIDER_FIRST_BAR_CLAIM
    return FirstBarEvidence(grade=grade, claim=claim, reasons=(), flags=tuple(flags), **base)


# --- stage 3: aggregated report (no identifiers) ------------------------------------------------


@dataclass
class EvidenceReport:
    bar_evidence_version: str
    source: str
    universe_version: str | None
    inventory_versions: list[str]
    policy: dict
    series_total: int = 0
    by_grade: dict[str, int] = field(default_factory=dict)
    unusable_by_reason: dict[str, int] = field(default_factory=dict)
    flags: dict[str, int] = field(default_factory=dict)
    left_censored_by_cause: dict[str, int] = field(default_factory=dict)
    identity_by_method: dict[str, int] = field(default_factory=dict)
    quality_status_meta: dict[str, int] = field(default_factory=dict)
    quality_status: dict[str, int] = field(default_factory=dict)
    price_basis: dict[str, int] = field(default_factory=dict)
    provider_versions: dict[str, int] = field(default_factory=dict)
    bars_total: int = 0
    sessions_missing_total: int = 0
    unowned_bars_total: int = 0
    first_bar_min: str | None = None
    first_bar_max: str | None = None
    last_bar_min: str | None = None
    last_bar_max: str | None = None
    fetched_at_min: str | None = None
    fetched_at_max: str | None = None
    history_floor: str | None = None
    history_floor_status: str = HISTORY_FLOOR_STATUS
    provider_first_bar_claim: str = PROVIDER_FIRST_BAR_CLAIM
    point_in_time: bool = False
    pit_verified: bool = False
    model_changed: bool = False
    notes: str = (
        "read-only inventory; no listed_from, ticker span or model changed; no network; "
        "per-series rows are kept out of this report"
    )

    def to_dict(self) -> dict:
        return asdict(self)


def _count(c: Counter) -> dict[str, int]:
    return dict(sorted(c.items()))


def evidence_report(
    evidences: Iterable[FirstBarEvidence],
    *,
    source: str,
    policy: EvidencePolicy,
    universe_version: str | None,
    inventory_versions: Iterable[str] = (),
) -> EvidenceReport:
    evs = sorted(evidences, key=lambda e: (e.source, e.symbol))
    rep = EvidenceReport(
        BAR_EVIDENCE_VERSION,
        source,
        universe_version,
        sorted(inventory_versions),
        policy.to_dict(),
    )
    grades, reasons, flags, causes = Counter(), Counter(), Counter(), Counter()
    methods, qm, ql, pbs, pvs = Counter(), Counter(), Counter(), Counter(), Counter()
    firsts, lasts, fetched = [], [], []
    floor = None
    for e in evs:
        rep.series_total += 1
        grades[e.grade] += 1
        reasons.update(e.reasons)
        flags.update(e.flags)
        if e.grade == LEFT_CENSORED:
            causes["history_floor" if e.history_floor_hit else "requested_start"] += 1
        methods[e.identity_method or "none"] += 1
        qm[e.quality_status_meta] += 1
        ql[e.quality_status] += 1
        pbs[e.price_basis or "unknown"] += 1
        pvs[e.provider_version or "unknown"] += 1
        rep.bars_total += e.bars
        rep.sessions_missing_total += e.sessions_missing
        rep.unowned_bars_total += e.unowned_bars
        if e.first_bar:
            firsts.append(e.first_bar)
        if e.last_bar:
            lasts.append(e.last_bar)
        fetched.extend(t for t in (e.fetched_at_first, e.fetched_at_last) if t)
        floor = floor or e.history_floor
    rep.by_grade = {g: grades.get(g, 0) for g in GRADES}
    rep.unusable_by_reason = _count(reasons)
    rep.flags = _count(flags)
    rep.left_censored_by_cause = _count(causes)
    rep.identity_by_method = _count(methods)
    rep.quality_status_meta, rep.quality_status = _count(qm), _count(ql)
    rep.price_basis, rep.provider_versions = _count(pbs), _count(pvs)
    if firsts:
        rep.first_bar_min, rep.first_bar_max = min(firsts).isoformat(), max(firsts).isoformat()
    if lasts:
        rep.last_bar_min, rep.last_bar_max = min(lasts).isoformat(), max(lasts).isoformat()
    if fetched:
        rep.fetched_at_min, rep.fetched_at_max = min(fetched).isoformat(), max(fetched).isoformat()
    rep.history_floor = floor.isoformat() if floor else None
    return rep


def run_inventory(
    store: ParquetStore,
    source: str,
    *,
    model: UniverseModel | None,
    inventories: list[MassiveInventory] | None = None,
    policy: EvidencePolicy | None = None,
) -> tuple[list[FirstBarEvidence], EvidenceReport]:
    """Inventory → per-series evidence (kept in memory) → aggregated report."""
    policy = policy or EvidencePolicy()
    invs = inventories or []
    evs = [
        first_bar_evidence(store, f, model=model, inventories=invs, policy=policy)
        for f in inventory_local_series(store, source)
    ]
    rep = evidence_report(
        evs,
        source=source,
        policy=policy,
        universe_version=model.version if model else None,
        inventory_versions=[i.version for i in invs],
    )
    return evs, rep


def _strings(obj) -> Iterable[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, list | tuple):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


def assert_no_identifiers(payload: dict, forbidden: Iterable[str]) -> None:
    """Refuse a report in which any key or string value equals one of ``forbidden`` (symbols,
    instrument ids, FIGI, CIK). Counts and fixed vocabularies pass; identifiers do not."""
    bad = {f for f in forbidden if f}
    hits = sum(1 for s in _strings(payload) if s in bad)
    if hits:
        raise BarEvidenceError(f"report would contain {hits} identifier(s); refused")


def write_report(rep: EvidenceReport, path: Path, forbidden: Iterable[str] = ()) -> Path:
    payload = rep.to_dict()
    assert_no_identifiers(payload, forbidden)
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    return path
