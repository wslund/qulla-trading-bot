"""Instrument register from U0 snapshots already on disk (no network).

Input: the latest *complete* ``nasdaq_trader`` snapshot (required) and optionally an
Alpaca assets snapshot. Both are verified (status, sha256) by the U0 loaders in
data/universe_compare.py before use.

Output: a timestamped register snapshot ``<root>/register/<UTC stamp>/`` with
``register.parquet`` (one row per symbol, include flag and exclusion reason) and
``manifest.json`` (input snapshot dirs and hashes, counts, grade). The grade is always
``current_listing_not_pit``: today's list is never a historical universe (D-027). Old
register snapshots are kept; together they form a *forward-archived* series, which is the
only kind that can later become point-in-time evidence.

Common-stock filter [A]: Nasdaq Trader has no security-type column, so warrants, units,
rights, preferreds and notes are excluded by name. ETFs and test issues by flag.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from tradingbot.data.snapshots import SnapshotStore
from tradingbot.data.universe_compare import (
    ALPACA_EXCHANGE_MIC,
    NASDAQ_EXCHANGE_MIC,
    _parse_pipe,
    load_alpaca_observation,
    load_nasdaq_observation,
)
from tradingbot.workflow.marketdata import GRADE_CURRENT_LISTING

REGISTER_VERSION = "1"
NON_COMMON = re.compile(
    r"\b(warrants?|units?|rights?|preferred|preference|depositary shares? representing|"
    r"notes? due|debentures?|subordinated|%\s)",
    re.IGNORECASE,
)


def _exclusion(row: dict) -> str:
    if row.get("Test Issue", "N") == "Y":
        return "test_issue"
    if row.get("ETF", "N") == "Y":
        return "etf"
    name = row.get("Security Name", "")
    if NON_COMMON.search(name):
        return "non_common_by_name"
    sym = (row.get("Symbol") or row.get("ACT Symbol") or "").strip()
    if any(ch in sym for ch in "$^+"):
        return "special_symbol"
    return ""


def build_register(
    snapshot_root: Path, alpaca_source: str | None = None
) -> tuple[pd.DataFrame, dict]:
    snaps = SnapshotStore(snapshot_root)
    nd = snaps.latest_complete("nasdaq_trader")
    if nd is None:
        raise FileNotFoundError(f"no complete nasdaq_trader snapshot under {snapshot_root}")
    obs = load_nasdaq_observation(nd)  # verifies status + sha256
    man = snaps.read_manifest(nd)
    rows = []
    for f in man["files"]:
        for r in _parse_pipe((nd / f["name"]).read_bytes()):
            sym = (r.get("Symbol") or r.get("ACT Symbol") or "").strip()
            if not sym:
                continue
            mic = (
                "XNAS"
                if "Exchange" not in r
                else NASDAQ_EXCHANGE_MIC.get(r["Exchange"], f"other_{r['Exchange']}")
            )
            reason = _exclusion(r)
            rows.append(
                {
                    "symbol": sym,
                    "name": r.get("Security Name", ""),
                    "exchange_mic": mic,
                    "nasdaq_file": f["name"],
                    "financial_status": r.get("Financial Status", ""),
                    "include": reason == "",
                    "exclude_reason": reason,
                }
            )
    reg = pd.DataFrame(rows).drop_duplicates("symbol").sort_values("symbol").reset_index(drop=True)
    meta = {
        "register_version": REGISTER_VERSION,
        "universe_grade": GRADE_CURRENT_LISTING,
        "nasdaq_snapshot": str(nd),
        "nasdaq_fetched_at": obs.fetched_at,
        "nasdaq_provider_time": obs.provider_time,
        "nasdaq_sha256": obs.sha256_combined,
    }
    if alpaca_source:
        ad = snaps.latest_complete(alpaca_source)
        if ad is None:
            raise FileNotFoundError(f"no complete {alpaca_source} snapshot")
        aobs = load_alpaca_observation(ad)
        raw = json.loads((ad / "assets.json").read_bytes())
        ex = {
            str(a.get("symbol")): ALPACA_EXCHANGE_MIC.get(str(a.get("exchange")), "") for a in raw
        }
        reg["alpaca_tradable"] = reg["symbol"].isin(aobs.symbols)
        reg["alpaca_exchange_mic"] = reg["symbol"].map(ex).fillna("")
        reg.loc[reg["include"] & ~reg["alpaca_tradable"], "exclude_reason"] = "not_alpaca_tradable"
        reg["include"] = reg["exclude_reason"] == ""
        meta.update(
            alpaca_snapshot=str(ad),
            alpaca_fetched_at=aobs.fetched_at,
            alpaca_sha256=aobs.sha256_combined,
        )
    meta["counts"] = {
        "rows": int(len(reg)),
        "included": int(reg["include"].sum()),
        "excluded_by_reason": {
            k: int(v)
            for k, v in reg.loc[~reg["include"], "exclude_reason"]
            .value_counts()
            .sort_index()
            .items()
        },
        "included_by_exchange": {
            k: int(v)
            for k, v in reg.loc[reg["include"], "exchange_mic"].value_counts().sort_index().items()
        },
    }
    return reg, meta


def save_register(reg: pd.DataFrame, meta: dict, root: Path, now: datetime | None = None) -> Path:
    now = now or datetime.now(UTC)
    base = root / "register"
    d = base / f"{now:%Y%m%dT%H%M%SZ}"
    k = 0
    while d.exists():
        k += 1
        d = base / f"{now:%Y%m%dT%H%M%SZ}_{k}"
    d.mkdir(parents=True)
    reg.to_parquet(d / "register.parquet", index=False)
    meta = {
        **meta,
        "created_at": now.isoformat(),
        "sha256": hashlib.sha256((d / "register.parquet").read_bytes()).hexdigest(),
    }
    (d / "manifest.json").write_text(json.dumps(meta, indent=2, sort_keys=True))
    return d


def latest_register(root: Path) -> Path | None:
    base = root / "register"
    dirs = (
        sorted(p for p in base.iterdir() if p.is_dir() and (p / "manifest.json").exists())
        if base.exists()
        else []
    )
    return dirs[-1] if dirs else None


def load_register(d: Path) -> tuple[pd.DataFrame, dict]:
    meta = json.loads((d / "manifest.json").read_text())
    if hashlib.sha256((d / "register.parquet").read_bytes()).hexdigest() != meta["sha256"]:
        raise ValueError(f"{d}: register.parquet sha256 mismatch")
    return pd.read_parquet(d / "register.parquet"), meta


def coverage(reg: pd.DataFrame, store_root: Path, source: str, asof=None) -> dict:
    """How much of the included register has a stored series (and one reaching ``asof``)."""
    from tradingbot.data.store import ParquetStore

    store = ParquetStore(store_root)
    inc = reg.loc[reg["include"], "symbol"]
    have = [s for s in inc if store.processed_path(source, s).exists()]
    out = {"included": int(len(inc)), "stored": len(have)}
    if asof is not None:
        fresh = 0
        for s in have:
            try:
                end = store.read_meta(source, s).get("actual_end")
            except FileNotFoundError:
                continue
            fresh += bool(end) and str(end) >= str(asof)
        out["fresh_to_asof"] = int(fresh)
    out["missing"] = out["included"] - out["stored"]
    return out
