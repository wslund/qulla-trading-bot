"""Daily workflow: one call from market data to a stored, reproducible run.

``run_daily`` is a pure function of (market data, asof, config, previous watchlist) except
for ``created_at`` and the run id. Its output directory is never overwritten. Nothing
places orders or contacts a broker; plans are preliminary and for manual review.

Shadow log: every executable plan is appended to ``<out>/shadow/decisions.jsonl``.
``mode = live_shadow`` only when the record was written before the open (09:30 New York)
of the decision session; otherwise ``replay``, which is never evidence of anything.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from tradingbot.data.quality import trading_sessions
from tradingbot.scanner.rules import RULE_NAMES
from tradingbot.workflow import watchlist as wl
from tradingbot.workflow.context import LeaderParams, market_context, rank_leaders
from tradingbot.workflow.marketdata import MarketData
from tradingbot.workflow.plans import (
    PlanParams,
    RuleQualityScorer,
    Scorer,
    plan_for,
    portfolio_check,
)
from tradingbot.workflow.prepare import PrepareParams, prepare_series
from tradingbot.workflow.report import render_report
from tradingbot.workflow.setups import (
    SETUP_STATUS,
    SetupParams,
    detect_breakout,
    detect_ep,
    detect_parabolic_long,
    detect_parabolic_short,
)

WORKFLOW_VERSION = "0.1"

# Capability status shown in every report (implemented / partial / signal_only / missing).
CAPABILITIES: dict[str, tuple[str, str]] = {
    "data_adapter": ("implemented", "MarketData: syntetisk, lokal ParquetStore"),
    "instrument_register": (
        "implemented",
        "Från U0-ögonblicksbild (nasdaq_trader); dagens lista, ej PIT",
    ),
    "bulk_fetch": (
        "implemented",
        "Återupptagbar, torrkörning som standard; riktig hämtning kräver godkännande",
    ),
    "momentum_leaders": ("implemented", "1/3/6 mån percentil; reserv top-N vid litet universum"),
    "market_context": ("partial", "Index-SMA-varianter [H] + bredd; ingen gating som standard"),
    **{f"setup_{k}": v for k, v in SETUP_STATUS.items()},
    "quality_score": ("partial", "Regelbaserad [A]; AI-krok (Scorer) finns, ingen modell"),
    "plans_and_risk": (
        "partial",
        "Daglig referens + ADR-tak + RISK_MODEL-storlek; tom portfölj antas",
    ),
    "watchlist": ("implemented", "JSON, endast framåt i tid, utgång efter N sessioner"),
    "intraday_orh_entry": ("missing", "Minutdata krävs (signals/orb.py finns för backtest)"),
    "premarket_gappers": ("missing", "Ingen pre-market-källa"),
    "catalyst_news": ("missing", "Ingen nyhets-/rapportkälla"),
    "split_corporate_actions": ("missing", "Alpaca corporate actions ej anslutet; se split_policy"),
    "pit_universe": ("missing", "Historiskt universum ej verifierat (D-027)"),
}


@dataclass(frozen=True)
class WorkflowConfig:
    equity_usd: float
    index_symbol: str | None = None
    regime_gate: str | None = None  # a scanner.regime variant name, or None (report only)
    prepare: PrepareParams = field(default_factory=PrepareParams)
    setups: SetupParams = field(default_factory=SetupParams)
    leaders: LeaderParams = field(default_factory=LeaderParams)
    watch: wl.WatchParams = field(default_factory=wl.WatchParams)


@dataclass
class DailyResult:
    run_dir: Path
    summary: dict
    report: str
    tables: dict[str, pd.DataFrame]


def next_session(asof: date) -> date:
    s = trading_sessions("XNYS", asof - timedelta(days=7), asof + timedelta(days=14))
    days = [d.date() for d in s]
    if asof not in days:
        raise ValueError(f"{asof} is not an XNYS session")
    return next(d for d in days if d > asof)


def _jsonable(x):
    if is_dataclass(x):
        return _jsonable(asdict(x))
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_jsonable(v) for v in x]
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, np.generic):
        return x.item()
    if isinstance(x, float) and not np.isfinite(x):
        return None
    return x


def _git() -> dict:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain"], capture_output=True, text=True, check=True
            ).stdout.strip()
        )
        return {"commit": commit, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def _fingerprint(frames: dict[str, pd.DataFrame], config: dict, asof: date) -> str:
    h = hashlib.sha256()
    h.update(json.dumps({"asof": asof.isoformat(), "config": config}, sort_keys=True).encode())
    for k in sorted(frames):
        h.update(k.encode())
        h.update(pd.util.hash_pandas_object(frames[k], index=False).to_numpy().tobytes())
    return h.hexdigest()


def _failed_rules(row: pd.Series) -> list[str]:
    return [n for n in RULE_NAMES if pd.notna(row[f"rule_{n}"]) and not bool(row[f"rule_{n}"])]


def analyse(
    market: MarketData, asof: date, cfg: WorkflowConfig, scorer: Scorer | None = None
) -> dict:
    """All computations for one day, no I/O except reading market data."""
    scorer = scorer or RuleQualityScorer()
    nxt = next_session(asof)
    statuses, frames, errors = [], {}, []
    index_df = None
    for sym in market.symbols():
        try:
            raw = market.bars(sym)
        except FileNotFoundError:
            raw = None  # not in the store -> reported as no_data
        except Exception as e:  # noqa: BLE001 - per-symbol isolation, reported
            raw = None
            errors.append({"ticker": sym, "stage": "read", "error": repr(e)})
        if sym == cfg.index_symbol:
            ip = PrepareParams(min_price=None, min_dollar_volume=None, split_policy="infer_clean")
            st, df = prepare_series(sym, raw, asof, ip)
            index_df = df
            statuses.append({**asdict(st), "role": "index"})
            continue
        st, df = prepare_series(sym, raw, asof, cfg.prepare)
        statuses.append({**asdict(st), "role": "stock"})
        if df is not None:
            frames[sym] = df

    ctx = market_context(index_df, frames, nxt)
    if cfg.index_symbol and index_df is None:
        ctx["index_missing"] = cfg.index_symbol
    leaders, small = rank_leaders(frames, nxt, cfg.leaders) if frames else (pd.DataFrame(), True)
    rs = dict(zip(leaders.get("ticker", []), leaders.get("best_pct", []), strict=False))

    setups, near, rule_fail = [], [], {n: 0 for n in RULE_NAMES}
    for sym, df in frames.items():
        try:
            s, row = detect_breakout(df, asof, nxt, cfg.setups)
            if s is not None:
                setups.append(s)
            else:
                failed = _failed_rules(row)
                for n in failed:
                    rule_fail[n] += 1
                if 0 < len(failed) <= cfg.setups.near_miss_max_failed:
                    near.append(
                        {
                            "ticker": sym,
                            "failed": ",".join(failed),
                            "rules_passed": int(row["rules_passed"]),
                            "rules_total": int(row["rules_total"]),
                        }
                    )
                if row.get("levels_error"):
                    errors.append({"ticker": sym, "stage": "levels", "error": row["levels_error"]})
            for det in (detect_ep, detect_parabolic_short, detect_parabolic_long):
                hit = det(df, asof, nxt, cfg.setups)
                if hit is not None:
                    setups.append(hit)
        except Exception as e:  # noqa: BLE001
            errors.append({"ticker": sym, "stage": "setups", "error": repr(e)})

    plan_p = PlanParams(equity_usd=cfg.equity_usd)
    gate = None
    if cfg.regime_gate:
        gate = ctx["variants"].get(cfg.regime_gate)
    plans = []
    for s in setups:
        score, comp = scorer.score(s, rs.get(s.ticker))
        p = plan_for(s, plan_p)
        p.update(
            score=score,
            scorer=scorer.name,
            flags=",".join(s.flags),
            score_components=json.dumps(_jsonable(comp), sort_keys=True),
        )
        if p["status"] == "sized" and cfg.regime_gate and gate is not True:
            p["status"] = "blocked_by_regime"
        plans.append(p)
    portfolio_check(plans, plan_p)

    qualified: dict[str, list[str]] = {}
    for s in setups:
        qualified.setdefault(s.ticker, []).append(s.setup)
    for n in near:
        qualified.setdefault(n["ticker"], []).append(f"near_breakout:{n['failed']}")
    if not leaders.empty:
        for tk in leaders.loc[leaders["is_leader"], "ticker"]:
            qualified.setdefault(tk, []).append("leader")

    return {
        "asof": asof,
        "next_session": nxt,
        "statuses": pd.DataFrame(statuses),
        "frames": frames,
        "index_df": index_df,
        "context": ctx,
        "leaders": leaders,
        "small_universe": small,
        "setups": pd.DataFrame([s.to_dict() for s in setups]),
        "plans": pd.DataFrame(plans),
        "near_misses": pd.DataFrame(near),
        "rule_failures": rule_fail,
        "errors": pd.DataFrame(errors),
        "qualified": qualified,
        "plan_params": plan_p,
    }


def _mode(created_at: datetime, nxt: date) -> str:
    open_ny = datetime(nxt.year, nxt.month, nxt.day, 9, 30, tzinfo=ZoneInfo("America/New_York"))
    return "live_shadow" if created_at < open_ny else "replay"


def run_daily(
    market: MarketData,
    asof: date,
    cfg: WorkflowConfig,
    out_dir: Path,
    watchlist_path: Path | None = None,
    scorer: Scorer | None = None,
    created_at: datetime | None = None,
) -> DailyResult:
    created_at = created_at or datetime.now(UTC)
    a = analyse(market, asof, cfg, scorer)
    config = _jsonable(cfg)
    fp = _fingerprint(
        {**a["frames"], **({"__index__": a["index_df"]} if a["index_df"] is not None else {})},
        config,
        asof,
    )

    watch_path = watchlist_path or (out_dir / "watchlist.json")
    state = wl.load(watch_path)
    new_state, changes = wl.update(state, asof, a["qualified"], cfg.watch)

    run_id = f"{created_at:%Y%m%dT%H%M%SZ}_{fp[:10]}"
    run_dir = out_dir / "runs" / asof.isoformat() / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    mode = _mode(created_at, a["next_session"])

    st = a["statuses"]
    summary = {
        "workflow_version": WORKFLOW_VERSION,
        "run_id": run_id,
        "created_at": created_at.isoformat(),
        "asof": asof.isoformat(),
        "decision_session": a["next_session"].isoformat(),
        "mode": mode,
        "source": market.source,
        "universe_grade": market.universe_grade,
        "input_fingerprint": fp,
        "git": _git(),
        "config": config,
        "plan_params": _jsonable(a["plan_params"]),
        "counts": {
            "symbols": int(len(st)),
            "accepted": int(st["accepted"].sum()) if len(st) else 0,
            "leaders": int(a["leaders"]["is_leader"].sum()) if len(a["leaders"]) else 0,
            "setups": int(len(a["setups"])),
            "sized_plans": int((a["plans"].get("status") == "sized").sum())
            if len(a["plans"])
            else 0,
            "errors": int(len(a["errors"])),
        },
        "small_universe": a["small_universe"],
        "market_context": _jsonable(a["context"]),
        "rule_failures": a["rule_failures"],
        "watchlist_changes": changes,
        "capabilities": {k: {"status": s, "note": n} for k, (s, n) in CAPABILITIES.items()},
    }
    report = render_report(a, summary, new_state)

    tables = {
        "data_quality": st,
        "leaders": a["leaders"],
        "setups": a["setups"],
        "plans": a["plans"],
        "near_misses": a["near_misses"],
        "errors": a["errors"],
    }
    for name, df in tables.items():
        if len(df):
            df.astype({c: str for c in df.columns if df[c].dtype == object}).to_parquet(
                run_dir / f"{name}.parquet", index=False
            )
    (run_dir / "summary.json").write_text(json.dumps(_jsonable(summary), indent=2, sort_keys=True))
    (run_dir / "report.md").write_text(report)
    (run_dir / "watchlist.json").write_text(json.dumps(new_state, indent=2, sort_keys=True))
    wl.save(new_state, watch_path)

    shadow = out_dir / "shadow" / "decisions.jsonl"
    shadow.parent.mkdir(parents=True, exist_ok=True)
    with shadow.open("a") as fh:
        for p in a["plans"].to_dict("records") if len(a["plans"]) else []:
            if p.get("status") in ("sized", "blocked_by_regime"):
                rec = {
                    "run_id": run_id,
                    "created_at": created_at.isoformat(),
                    "mode": mode,
                    "asof": asof.isoformat(),
                    "decision_session": a["next_session"].isoformat(),
                    "universe_grade": market.universe_grade,
                    **p,
                }
                fh.write(json.dumps(_jsonable(rec), sort_keys=True) + "\n")
    return DailyResult(run_dir, summary, report, tables)
