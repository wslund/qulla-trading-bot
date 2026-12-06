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
from tradingbot.data.universe_timeline import link_inventories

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


def write_report(
    rep: EvidenceReport, path: Path, forbidden: Iterable[str] = (), extra: dict | None = None
) -> Path:
    payload = rep.to_dict()
    if extra:
        payload.update(extra)
    assert_no_identifiers(payload, forbidden)
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    return path


# --- U2B-FREE-3C-2b: classification of unowned bars and activity support (read-only) ------------
#
# ``apply_bar_evidence`` is deferred (decision 2026-12-06): one provider's symbol continuity does
# not prove that the same instrument held the ticker 2016–2025. What follows only *describes*
# the bars nobody owns and counts activity on owned dates. Nothing here changes a model,
# ``members()`` or ``has_bar``.

CONFLICT_OTHER_OWNER = "conflict_other_owner"  # evidence that another instrument held the
# symbol on that very date
CONTRADICTED_OWNER = "contradicted_owner"  # evidence that the series' own instrument did
# not hold the symbol on that date
AFTER_LISTING_END = "after_listing_end"  # after the instrument's last closed listing
IN_TICKER_CHANGE_BOUND = "in_ticker_change_bound"  # inside an unresolved ticker change
GAP_BETWEEN_LISTINGS = "gap_between_listings"  # between two listings of the instrument
BEFORE_FIRST_LISTING = "before_first_listing"  # before anything the model knows
UNCLASSIFIED = "unclassified"  # identity not single, or no rule applies
# Priority order (first matching rule wins): (1) an observation puts the symbol on another
# instrument on that very date; (2) an observation says this instrument held another ticker
# that date, or was delisted before it; (3) the date lies in an unresolved ticker change of
# the instrument (needs timelines); (4) the model itself has the instrument listed under
# another ticker that date (only judged when timelines are known, else it may be a
# materialised ticker change); (5) after the last closed listing; (6) between two listings;
# (7) before the first listing; (8) unclassified – no single exact identity (unresolved,
# mixed, ambiguous, not exact, reuse risk) or no rule applies. Classes are mutually
# exclusive and sum to the unowned bars of the series; none of them assigns an owner.
UNOWNED_CLASSES = (
    CONFLICT_OTHER_OWNER,
    CONTRADICTED_OWNER,
    AFTER_LISTING_END,
    IN_TICKER_CHANGE_BOUND,
    GAP_BETWEEN_LISTINGS,
    BEFORE_FIRST_LISTING,
    UNCLASSIFIED,
)
SESSION_BUCKETS = ((0, 5, "0-5"), (6, 60, "6-60"), (61, 250, "61-250"), (251, None, ">250"))


def session_bucket(n: int | None) -> str:
    if n is None:
        return "unknown"
    if n < 0:
        return "negative"
    for lo, hi, label in SESSION_BUCKETS:
        if n >= lo and (hi is None or n <= hi):
            return label
    return "unknown"


def quality_issue_kind(issue: str) -> str:
    s = issue.lower()
    if "zero volume" in s:
        return "zero_volume"
    if "sessions without data" in s or "weekdays without data" in s or "gaps longer" in s:
        return "missing_sessions"
    if "split" in s:
        return "split_like"
    if "non-trading days" in s or "weekend" in s:
        return "calendar"
    return "other"


@dataclass(frozen=True)
class SeriesClassification:
    """Per-series result (kept in memory, never written): how the unowned bars distribute."""

    source: str
    symbol: str
    instrument_id: str | None
    bars: int
    owned_bars: int
    unowned_bars: int
    by_class: dict[str, int]
    owned_traded: int  # owned bar dates with volume > 0
    owned_zero_volume: int
    owned_sessions_checked: int  # owned sessions inside [first_bar, last_bar]
    owned_sessions_without_bar: int
    unowned_traded: int  # symbol bars without a verified owner, volume > 0
    first_owned: date | None
    last_owned: date | None
    identity_window_days: int | None  # calendar days first_owned..last_owned inclusive
    first_bar_before_first_listing: bool | None  # None: not computable
    bounds_available: bool
    quality_issue_kinds: dict[str, int]


def _owner_facts(model: UniverseModel, instrument_id: str):
    listings = sorted(
        (ls for ls in model.listings if ls.instrument_id == instrument_id),
        key=lambda ls: ls.listed_from,
    )
    own_spans = [s for s in model.ticker_spans if s.instrument_id == instrument_id]
    return listings, own_spans


def classify_unowned_date(
    d: date,
    *,
    symbol: str,
    instrument_id: str | None,
    model: UniverseModel,
    observations: list[InstrumentObservation],
    bounds,
    listings,
    own_spans,
) -> str:
    """Classify one bar date that no ticker span of ``symbol`` covers (priority in the module
    docstring). ``observations``: every Massive observation of ``symbol`` or of the instrument.
    ``bounds``: ticker change bounds of the instrument, or None when no timelines were given."""
    if instrument_id is None:
        return UNCLASSIFIED
    for o in observations:
        if o.ticker == symbol and o.instrument_id != instrument_id:
            held_on_d = (o.active and o.effective_date == d) or (
                not o.active and o.delisted_uncertainty is None and o.delisted_date == d
            )
            if held_on_d:
                return CONFLICT_OTHER_OWNER
    for o in observations:
        if o.instrument_id != instrument_id:
            continue
        if o.active and o.effective_date == d and o.ticker != symbol:
            return CONTRADICTED_OWNER
        if (
            not o.active
            and o.delisted_uncertainty is None
            and o.delisted_date is not None
            and o.delisted_date < d
        ):
            return CONTRADICTED_OWNER
    if bounds is not None:
        for b in bounds:
            if symbol in (b.from_ticker, b.to_ticker) and b.lo_exclusive < d <= b.hi_inclusive:
                return IN_TICKER_CHANGE_BOUND
        # Only with the bounds known can a span under another ticker be read as the model
        # contradicting this owner; without them it could be a materialised ticker change.
        if any(ls.covers(d) for ls in listings) and any(
            sp.covers(d) and sp.ticker != symbol for sp in own_spans
        ):
            return CONTRADICTED_OWNER
    closed = [ls.listed_to for ls in listings if ls.listed_to is not None]
    if listings and all(ls.listed_to is not None for ls in listings) and d > max(closed):
        return AFTER_LISTING_END
    for prev, nxt in zip(listings, listings[1:], strict=False):
        if prev.listed_to is not None and prev.listed_to < d < nxt.listed_from:
            return GAP_BETWEEN_LISTINGS
    if listings and d < listings[0].listed_from:
        return BEFORE_FIRST_LISTING
    return UNCLASSIFIED


def classify_series(
    store: ParquetStore,
    ev: FirstBarEvidence,
    *,
    model: UniverseModel | None,
    inventories: Iterable[MassiveInventory] = (),
    timelines: Iterable | None = None,
    policy: EvidencePolicy | None = None,
) -> SeriesClassification:
    """Re-read the stored bars of one series and classify the dates nobody owns. The identity
    is the one 3C-2a established (``ev.instrument_id``, exact); anything less → every unowned
    bar is ``unclassified`` (insufficient basis), never a guessed owner."""
    policy = policy or EvidencePolicy()
    src, sym = ev.source, ev.symbol
    empty: dict[str, int] = {c: 0 for c in UNOWNED_CLASSES}
    try:
        df = store.read_processed(src, sym)
    except (ValueError, FileNotFoundError):
        df = pd.DataFrame()
    if df.empty:
        return SeriesClassification(
            src, sym, ev.instrument_id, 0, 0, 0, dict(empty), 0, 0, 0, 0, 0,
            None, None, None, None, timelines is not None, {},
        )  # fmt: skip
    dates = [pd.Timestamp(v).date() for v in df["date"]]
    vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0).tolist()
    traded = {d for d, v in zip(dates, vol, strict=True) if v > 0}
    uniq = sorted(set(dates))
    rep = check_quality(df, calendar=policy.calendar)
    kinds = Counter(quality_issue_kind(i) for i in rep.issues)

    # Single exact identity without reuse risk, as 3C-2a established it; otherwise nothing is
    # classified (insufficient basis), and no owner is guessed from the symbol.
    iid = ev.instrument_id if ev.identity_confidence == EXACT and not ev.reuse_risk else None
    if model is None:
        by = dict(empty)
        by[UNCLASSIFIED] = len(uniq)
        return SeriesClassification(src, sym, None, len(uniq), 0, len(uniq), by, 0, 0, 0, 0,
                                    len(traded), None, None, None, None, timelines is not None,
                                    dict(sorted(kinds.items())))  # fmt: skip
    try:
        owners = model.owners_of(sym, uniq)
    except AmbiguousOwnerError:
        owners = dict.fromkeys(uniq)
        iid = None
    owned = [d for d, o in owners.items() if o is not None and o == iid]
    unowned = [d for d, o in owners.items() if o is None]
    foreign = [d for d, o in owners.items() if o is not None and o != iid]  # only when iid None
    obs = [
        o
        for inv in inventories
        for o in inv.observations
        if o.ticker == sym or (iid is not None and o.instrument_id == iid)
    ]
    bounds = None
    if timelines is not None:
        bounds = [b for t in timelines if t.instrument_id == iid for b in t.ticker_change_bounds]
    listings, own_spans = _owner_facts(model, iid) if iid else ([], [])
    by = dict(empty)
    for d in unowned:
        by[
            classify_unowned_date(
                d,
                symbol=sym,
                instrument_id=iid,
                model=model,
                observations=obs,
                bounds=bounds,
                listings=listings,
                own_spans=own_spans,
            )
        ] += 1
    by[UNCLASSIFIED] += len(foreign)  # no single identity: not ours to classify
    first_owned = min(owned) if owned else None
    last_owned = max(owned) if owned else None
    checked = without = 0
    if owned:
        sess = [s.date() for s in trading_sessions(policy.calendar, first_owned, last_owned)]
        owned_sess = [s for s, o in model.owners_of(sym, sess).items() if o == iid]
        checked = len(owned_sess)
        without = sum(1 for s in owned_sess if s not in set(uniq))
    window = (last_owned - first_owned).days + 1 if owned else None
    before_first = (uniq[0] < listings[0].listed_from) if (iid and listings) else None
    return SeriesClassification(
        src,
        sym,
        iid,
        len(uniq),
        len(owned),
        len(unowned) + len(foreign),
        by,
        sum(1 for d in owned if d in traded),
        sum(1 for d in owned if d not in traded),
        checked,
        without,
        sum(1 for d in unowned + foreign if d in traded),
        first_owned,
        last_owned,
        window,
        before_first,
        timelines is not None,
        dict(sorted(kinds.items())),
    )


@dataclass
class ClassificationReport:
    series_total: int = 0
    series_classified: int = 0  # single exact identity → rules applied
    series_without_identity: int = 0  # everything unclassified
    bars_total: int = 0
    owned_bars: int = 0
    unowned_bars: int = 0
    unowned_bars_share: float | None = None
    unowned_by_class: dict[str, int] = field(default_factory=dict)
    sum_check: bool = True  # classes sum to unowned_bars, per series and in total
    identity_window_days: dict = field(default_factory=dict)  # min/median/max/series
    identity_window_share: dict = field(default_factory=dict)  # owned_bars / bars
    first_bar_vs_floor_buckets: dict[str, int] = field(default_factory=dict)
    first_bar_vs_requested_start_buckets: dict[str, int] = field(default_factory=dict)
    series_with_first_bar_before_first_observation: int = 0
    series_first_bar_vs_observation_not_computable: int = 0
    reuse_check_coverage: dict = field(default_factory=dict)
    ticker_change_bounds_available: bool = False
    activity: dict[str, int] = field(default_factory=dict)
    quality_warn_by_kind: dict[str, int] = field(default_factory=dict)
    not_computable: list[str] = field(default_factory=list)
    point_in_time: bool = False
    pit_verified: bool = False
    model_changed: bool = False
    notes: str = (
        "apply_bar_evidence deferred; classes describe bars nobody owns, they assign no owner; "
        "unclassified = identity not single or no rule applies, never a guess"
    )

    def to_dict(self) -> dict:
        return asdict(self)


def _dist(values: list) -> dict:
    if not values:
        return {"series": 0}
    v = sorted(values)
    return {"series": len(v), "min": v[0], "median": v[len(v) // 2], "max": v[-1]}


def classification_report(
    classes: Iterable[SeriesClassification],
    evidences: Iterable[FirstBarEvidence],
    *,
    policy: EvidencePolicy,
    inventories: Iterable[MassiveInventory] = (),
    bounds_available: bool = False,
) -> ClassificationReport:
    pairs = list(zip(classes, evidences, strict=True))  # same order, one evidence per series
    rep = ClassificationReport(ticker_change_bounds_available=bounds_available)
    by = Counter()
    windows, shares, floors, starts = [], [], Counter(), Counter()
    act = Counter()
    kinds = Counter()
    for c, e in pairs:
        rep.series_total += 1
        if c.instrument_id is None:
            rep.series_without_identity += 1
        else:
            rep.series_classified += 1
        rep.bars_total += c.bars
        rep.owned_bars += c.owned_bars
        rep.unowned_bars += c.unowned_bars
        by.update(c.by_class)
        if sum(c.by_class.values()) != c.unowned_bars:
            rep.sum_check = False
        if c.identity_window_days is not None:
            windows.append(c.identity_window_days)
        if c.bars:
            shares.append(round(c.owned_bars / c.bars, 4))
        if e.first_bar is not None:
            if e.history_floor is None:
                floors["no_floor"] += 1
            elif e.first_bar < e.history_floor:
                floors["before_floor"] += 1
            else:
                n = _sessions(policy.calendar, e.history_floor, e.first_bar - timedelta(days=1))
                floors[session_bucket(n)] += 1
            starts[session_bucket(e.gap_before_first_sessions)] += 1
        if c.first_bar_before_first_listing is None:
            rep.series_first_bar_vs_observation_not_computable += 1
        elif c.first_bar_before_first_listing:
            rep.series_with_first_bar_before_first_observation += 1
        act["owned_bars_traded"] += c.owned_traded
        act["owned_bars_zero_volume"] += c.owned_zero_volume
        act["owned_sessions_checked"] += c.owned_sessions_checked
        act["owned_sessions_without_bar"] += c.owned_sessions_without_bar
        act["symbol_bars_unowned"] += c.unowned_bars
        act["symbol_bars_unowned_traded"] += c.unowned_traded
        kinds.update(c.quality_issue_kinds)
    rep.unowned_by_class = {k: by.get(k, 0) for k in UNOWNED_CLASSES}
    if sum(rep.unowned_by_class.values()) != rep.unowned_bars:
        rep.sum_check = False
    rep.unowned_bars_share = round(rep.unowned_bars / rep.bars_total, 4) if rep.bars_total else None
    rep.identity_window_days = _dist(windows)
    rep.identity_window_share = _dist(shares)
    rep.first_bar_vs_floor_buckets = dict(sorted(floors.items()))
    rep.first_bar_vs_requested_start_buckets = dict(sorted(starts.items()))
    invs = list(inventories)
    excl = Counter()
    for inv in invs:
        excl.update(inv.report.excluded_by_reason)
    rep.reuse_check_coverage = {
        "inventories": len(invs),
        "effective_dates": sorted(i.effective_date.isoformat() for i in invs),
        "observations": sum(len(i.observations) for i in invs),
        "inactive_observations": sum(1 for i in invs for o in i.observations if not o.active),
        "inactive_without_date": sum(
            1 for i in invs for o in i.observations if not o.active and o.delisted_date is None
        ),
        "rows_not_visible_to_reuse_check": sum(excl.values()),
        "rows_not_visible_by_reason": dict(sorted(excl.items())),
    }
    rep.activity = {k: act.get(k, 0) for k in (
        "owned_bars_traded", "owned_bars_zero_volume", "owned_sessions_checked",
        "owned_sessions_without_bar", "symbol_bars_unowned", "symbol_bars_unowned_traded",
    )}  # fmt: skip
    rep.quality_warn_by_kind = dict(sorted(kinds.items()))
    if not bounds_available:
        rep.not_computable.append("in_ticker_change_bound: no timelines (pass --inventory)")
    if not invs:
        rep.not_computable.append("conflict/contradiction by observation: no inventories")
    if rep.series_first_bar_vs_observation_not_computable:
        rep.not_computable.append(
            f"first_bar_vs_first_observation: {rep.series_first_bar_vs_observation_not_computable}"
            " series without single identity or listing"
        )
    if not rep.sum_check:
        rep.not_computable.append("sum_check failed: classes do not sum to unowned_bars")
    return rep


def run_classification(
    store: ParquetStore,
    source: str,
    *,
    model: UniverseModel | None,
    inventories: list[MassiveInventory] | None = None,
    policy: EvidencePolicy | None = None,
) -> tuple[
    list[FirstBarEvidence], EvidenceReport, list[SeriesClassification], ClassificationReport
]:
    """3C-2a inventory followed by the 3C-2b classification, all read-only."""
    policy = policy or EvidencePolicy()
    invs = inventories or []
    evs, rep = run_inventory(store, source, model=model, inventories=invs, policy=policy)
    timelines = link_inventories(invs)[0] if invs else None
    cls = [
        classify_series(store, e, model=model, inventories=invs, timelines=timelines, policy=policy)
        for e in evs
    ]
    crep = classification_report(
        cls, evs, policy=policy, inventories=invs, bounds_available=timelines is not None
    )
    return evs, rep, cls, crep
