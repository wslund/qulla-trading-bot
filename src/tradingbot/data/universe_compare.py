"""U2B-FREE-3C-1: local coverage comparison between U0 observations and Massive reconstructions.

Reads snapshots already on disk (no network), verifies them (status complete, sha256 per
file, the same parsers U0/U2B use) and reports **aggregated counts only**: how many symbols
each source lists, how many overlap, how many are only in one of them, and how uncertain
the identities are. It never prints a ticker, a FIGI or a CIK.

What the three sources are (and are not):
- **Nasdaq Trader** (U0): a *current* list fetched at ``fetched_at``; the file states a
  ``File Creation Time`` (``provider_time``) **without a timezone** – it is carried as text.
  Rows have a symbol, exchange letter, ETF and test-issue flags. No FIGI, no CIK.
- **Alpaca assets** (U0): a *current* list fetched at ``fetched_at``; ``provider_time`` is
  None – the fetch time is **not** a verified validity time. Rows have symbol, exchange,
  status, tradable, Alpaca's own ``id``. No FIGI, no CIK.
- **Massive tickers** (U2B-FREE-1): a list *about* ``effective_date`` but fetched later and
  reconstructed from the vendor's current records (``effective_dated_reconstructed``). Rows
  have symbol, type, exchange, FIGI/CIK where present.

Therefore every cross-source match in this report is a **symbol-level overlap on
different observation dates** (``observation_dates_differ`` is always written). U0 carries
no FIGI/CIK, so no cross-source identity can be verified: ``identity_verified_cross_source``
is always 0 and ``pit_verified`` is never set. A symbol only in one source is reported as
such – not as an IPO, a delisting or a vendor error; the sources may simply describe
different days, or spell the same share class differently (``convention_suspects`` counts
symbols with '.', '-', '/', '=' or ' ' that are known to differ between conventions).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from tradingbot.data.snapshots import COMPLETE, check_alpaca_assets, check_nasdaq_file
from tradingbot.data.universe_massive import (
    COMMON_STOCK,
    MAIN_EXCHANGES,
    US,
    LoadedSnapshot,
    exclusion_reason,
    load_snapshot,
)

COMPARE_VERSION = "1"
# Nasdaq Trader "Exchange" letters in otherlisted.txt → MIC used by Massive
NASDAQ_EXCHANGE_MIC = {"A": "XASE", "N": "XNYS", "P": "ARCX", "Z": "BATS", "V": "IEXG"}
ALPACA_EXCHANGE_MIC = {
    "NASDAQ": "XNAS",
    "NYSE": "XNYS",
    "ARCA": "ARCX",
    "AMEX": "XASE",
    "BATS": "BATS",
}
CONVENTION_CHARS = ".-/= "


class CompareError(ValueError):
    pass


@dataclass(frozen=True)
class SourceObservation:
    """One verified source, reduced to symbol sets and its three kinds of time."""

    source: str
    directory: str
    fetched_at: str  # our fetch (knowledge) time – U0 sources: observation time
    provider_time: str | None  # the provider's own stamp, as given (Nasdaq: no timezone)
    effective_date: str | None  # Massive only: the date the list is *about*
    kind: str  # observation | reconstruction
    rows_total: int
    symbols: frozenset[str]  # the comparable set (see per-source rules)
    excluded_by_reason: dict[str, int]
    by_exchange: dict[str, int]
    sha256_combined: str
    note: str


def _verify_u0(directory: Path, source: str) -> dict:
    d = Path(directory)
    man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    if man.get("source") != source:
        raise CompareError(f"{d}: source {man.get('source')!r} is not {source}")
    if man.get("status") != COMPLETE:
        raise CompareError(f"{d}: status {man.get('status')!r}; only complete snapshots compare")
    for f in man["files"]:
        p = d / f["name"]
        if not p.exists():
            raise CompareError(f"{d}: {f['name']} missing")
        if hashlib.sha256(p.read_bytes()).hexdigest() != f.get("sha256"):
            raise CompareError(f"{d}: {f['name']} sha256 mismatch")
        if not f.get("complete"):
            raise CompareError(f"{d}: {f['name']} not complete")
    return man


def _parse_pipe(data: bytes) -> list[dict]:
    ok, n, _ptime, err = check_nasdaq_file(data)
    if not ok:
        raise CompareError(f"nasdaq file failed its completeness check: {err}")
    lines = [ln for ln in data.decode("utf-8").splitlines() if ln.strip()]
    header = lines[0].split("|")
    return [dict(zip(header, ln.split("|"), strict=False)) for ln in lines[1:-1]]


def load_nasdaq_observation(directory: Path) -> SourceObservation:
    """Nasdaq Trader symbol directory: comparable set = non-test, non-ETF symbols. The
    nasdaqlisted ``Symbol`` and the otherlisted ``ACT Symbol`` use the dot convention that
    Massive and Alpaca also use; ``NASDAQ Symbol``/``CQS Symbol`` are not used."""
    d = Path(directory)
    man = _verify_u0(d, "nasdaq_trader")
    excl: Counter[str] = Counter()
    by_ex: Counter[str] = Counter()
    symbols: set[str] = set()
    total = 0
    ptimes = []
    for f in man["files"]:
        rows = _parse_pipe((d / f["name"]).read_bytes())
        if f.get("provider_time"):
            ptimes.append(str(f["provider_time"]))
        for r in rows:
            total += 1
            sym = (r.get("Symbol") or r.get("ACT Symbol") or "").strip()
            if not sym:
                excl["no_symbol"] += 1
                continue
            if r.get("Test Issue", "N") == "Y":
                excl["test_issue"] += 1
                continue
            if r.get("ETF", "N") == "Y":
                excl["etf"] += 1
                continue
            mic = (
                "XNAS"
                if "Exchange" not in r
                else NASDAQ_EXCHANGE_MIC.get(r["Exchange"], f"other_{r['Exchange']}")
            )
            by_ex[mic] += 1
            symbols.add(sym)
    return SourceObservation(
        "nasdaq_trader",
        str(d),
        man["fetched_at"],
        ";".join(sorted(set(ptimes))) or None,
        None,
        "observation",
        total,
        frozenset(symbols),
        dict(sorted(excl.items())),
        dict(sorted(by_ex.items())),
        man.get("sha256_combined", ""),
        "provider_time = 'File Creation Time' trailer, no timezone stated; current list at fetch",
    )


def load_alpaca_observation(directory: Path) -> SourceObservation:
    """Alpaca /v2/assets: comparable set = status active, tradable, class us_equity. Alpaca
    does not say what the instrument is (ETFs are included) and gives no FIGI/CIK."""
    d = Path(directory)
    man = _verify_u0(d, man_source_alpaca(d))
    data = (d / "assets.json").read_bytes()
    ok, n, err = check_alpaca_assets(data)
    if not ok:
        raise CompareError(f"alpaca assets failed completeness check: {err}")
    rows = json.loads(data.decode("utf-8"))
    excl: Counter[str] = Counter()
    by_ex: Counter[str] = Counter()
    symbols: set[str] = set()
    for r in rows:
        sym = str(r.get("symbol") or "").strip()
        if not sym:
            excl["no_symbol"] += 1
            continue
        if r.get("class") != "us_equity":
            excl[f"class_{r.get('class')}"] += 1
            continue
        if r.get("status") != "active":
            excl[f"status_{r.get('status')}"] += 1
            continue
        if not r.get("tradable", False):
            excl["not_tradable"] += 1
            continue
        by_ex[ALPACA_EXCHANGE_MIC.get(str(r.get("exchange")), f"other_{r.get('exchange')}")] += 1
        symbols.add(sym)
    return SourceObservation(
        man["source"],
        str(d),
        man["fetched_at"],
        None,
        None,
        "observation",
        len(rows),
        frozenset(symbols),
        dict(sorted(excl.items())),
        dict(sorted(by_ex.items())),
        man.get("sha256_combined", ""),
        "fetched_at is a fetch time, not a verified validity time; no provider time; ETFs included",
    )


def man_source_alpaca(d: Path) -> str:
    man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    src = str(man.get("source", ""))
    if not src.startswith("alpaca_assets_"):
        raise CompareError(f"{d}: source {src!r} is not an alpaca_assets snapshot")
    return src


def load_massive_observation(
    directory: Path,
) -> tuple[SourceObservation, SourceObservation, LoadedSnapshot]:
    """Massive: returns (all active rows, strict common-stock subset, raw snapshot). The strict
    subset applies U2B-FREE-2B's filter (CS, us, main exchanges)."""
    snap = load_snapshot(Path(directory))  # verifies status, sha256, pages, rows
    by_ex: Counter[str] = Counter()
    excl: Counter[str] = Counter()
    all_active: set[str] = set()
    strict: set[str] = set()
    for r in snap.active:
        sym = str(r.get("ticker") or "").strip()
        if not sym:
            excl["no_symbol"] += 1
            continue
        all_active.add(sym)
        why = exclusion_reason(r)
        if why is None:
            strict.add(sym)
            by_ex[r["primary_exchange"]] += 1
        else:
            excl[why] += 1
    base = dict(
        directory=str(snap.directory),
        fetched_at=snap.fetched_at.isoformat(),
        provider_time=None,
        effective_date=snap.effective_date.isoformat(),
        kind="reconstruction",
        sha256_combined=snap.sha256_combined,
    )
    all_obs = SourceObservation(
        "massive_active_all",
        rows_total=len(snap.active),
        symbols=frozenset(all_active),
        excluded_by_reason={},
        by_exchange={},
        note=f"{snap.label}: every active row for effective_date, any type",
        **base,
    )
    strict_obs = SourceObservation(
        "massive_active_cs",
        rows_total=len(snap.active),
        symbols=frozenset(strict),
        excluded_by_reason=dict(sorted(excl.items())),
        by_exchange=dict(sorted(by_ex.items())),
        note=f"{snap.label}: type={COMMON_STOCK}, locale={US}, exchange in {MAIN_EXCHANGES}",
        **base,
    )
    return all_obs, strict_obs, snap


# --- comparison -----------------------------------------------------------------------------------


@dataclass
class PairComparison:
    a: str
    b: str
    a_time: str
    b_time: str
    observation_dates_differ: bool
    days_between: int | None
    a_symbols: int
    b_symbols: int
    overlap: int
    only_in_a: int
    only_in_b: int
    overlap_share_of_a: float
    overlap_share_of_b: float
    only_in_a_convention_suspects: int
    only_in_b_convention_suspects: int
    identity_verified_cross_source: int = 0  # no shared identifier exists between U0 and Massive
    basis: str = "symbol_overlap_unverified"
    note: str = ""


@dataclass
class CoverageReport:
    sources: dict[str, dict]
    pairs: list[dict]
    massive_identity: dict[str, int] = field(default_factory=dict)
    massive_inactive: dict[str, int] = field(default_factory=dict)
    pit_verified: bool = False
    compare_version: str = COMPARE_VERSION
    note: str = (
        "symbol-level overlap between lists observed/reconstructed on different dates; no "
        "cross-source identity can be verified (U0 has no FIGI/CIK); differences are not "
        "classified as IPOs, delistings or errors; nothing here verifies point-in-time coverage"
    )

    def to_dict(self) -> dict:
        return asdict(self)


def _time_of(o: SourceObservation) -> tuple[str, date]:
    if o.effective_date:
        return (
            f"effective_date={o.effective_date} (fetched {o.fetched_at[:10]})",
            date.fromisoformat(o.effective_date),
        )
    return (
        f"fetched_at={o.fetched_at[:10]} (provider_time={o.provider_time})",
        datetime.fromisoformat(o.fetched_at).date(),
    )


def _suspects(symbols: set[str]) -> int:
    return sum(1 for s in symbols if any(c in s for c in CONVENTION_CHARS))


def compare_pair(a: SourceObservation, b: SourceObservation) -> PairComparison:
    ta, da = _time_of(a)
    tb, db = _time_of(b)
    only_a, only_b = a.symbols - b.symbols, b.symbols - a.symbols
    ov = len(a.symbols & b.symbols)
    return PairComparison(
        a.source, b.source, ta, tb, da != db, abs((db - da).days),
        len(a.symbols), len(b.symbols), ov, len(only_a), len(only_b),
        round(ov / len(a.symbols), 4) if a.symbols else 0.0,
        round(ov / len(b.symbols), 4) if b.symbols else 0.0,
        _suspects(only_a), _suspects(only_b),
        note=(
            f"{a.kind} vs {b.kind}; dates differ by {abs((db - da).days)} days – a symbol in one "
            "list only may have been listed/delisted in between, be spelled differently, or be "
            "classified differently; none of that is decided here"
        ),
    )  # fmt: skip


def coverage_report(
    nasdaq: SourceObservation | None,
    alpaca: SourceObservation | None,
    massive: tuple[SourceObservation, SourceObservation, LoadedSnapshot] | None,
) -> CoverageReport:
    sources: dict[str, dict] = {}
    obs: list[SourceObservation] = []
    for o in (nasdaq, alpaca):
        if o is not None:
            obs.append(o)
    m_all = m_cs = None
    if massive is not None:
        m_all, m_cs, snap = massive
        obs += [m_all, m_cs]
    for o in obs:
        d = asdict(o)
        d["symbols"] = len(o.symbols)  # counts only
        sources[o.source] = d
    pairs: list[dict] = []
    if nasdaq is not None and alpaca is not None:
        pairs.append(asdict(compare_pair(nasdaq, alpaca)))
    for u0 in (nasdaq, alpaca):
        if u0 is not None and m_cs is not None:
            pairs.append(asdict(compare_pair(u0, m_cs)))
            pairs.append(asdict(compare_pair(u0, m_all)))
    rep = CoverageReport(sources, pairs)
    if massive is not None:
        strict_rows = [r for r in snap.active if exclusion_reason(r) is None]
        rep.massive_identity = {
            "strict_rows": len(strict_rows),
            "with_share_class_figi": sum(1 for r in strict_rows if r.get("share_class_figi")),
            "with_composite_figi_only": sum(
                1 for r in strict_rows if not r.get("share_class_figi") and r.get("composite_figi")
            ),
            "without_any_figi": sum(
                1
                for r in strict_rows
                if not r.get("share_class_figi") and not r.get("composite_figi")
            ),
            "without_cik": sum(1 for r in strict_rows if not r.get("cik")),
        }
        inactive_syms = {str(r.get("ticker") or "") for r in snap.inactive}
        rep.massive_inactive = {
            "rows": len(snap.inactive),
            "with_delisted_utc": sum(1 for r in snap.inactive if r.get("delisted_utc")),
        }
        for u0 in (nasdaq, alpaca):
            if u0 is not None:
                only = u0.symbols - m_all.symbols
                rep.massive_inactive[f"{u0.source}_only_symbols_present_as_massive_inactive"] = len(
                    only & inactive_syms
                )
    return rep
