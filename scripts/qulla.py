"""Qulla daily workflow CLI. No orders, no broker calls. See docs/WORKFLOW.md.

  uv run python scripts/qulla.py demo                        # synthetic market, full report
  uv run python scripts/qulla.py demo --days 3               # three sessions, watchlist evolves
  uv run python scripts/qulla.py daily --source alpaca --asof 2026-12-18 --index SPY
  uv run python scripts/qulla.py register                    # register from U0 snapshots
  uv run python scripts/qulla.py fetch --start 2025-06-01 --end 2026-12-18     # dry run
  uv run python scripts/qulla.py fetch ... --execute         # real fetch: needs approval

Outputs go under data/workflow/ (git-ignored): runs/<asof>/<run_id>/{report.md,
summary.json, *.parquet, watchlist.json}, watchlist.json, shadow/decisions.jsonl,
register/<stamp>/, fetch/progress.jsonl.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tradingbot.data.quality import trading_sessions
from tradingbot.risk.costs import FX_RATE_PILOT
from tradingbot.risk.sizing import EQUITY_START_SEK
from tradingbot.workflow.daily import WorkflowConfig, run_daily
from tradingbot.workflow.marketdata import GRADE_CURRENT_LISTING, StoreMarketData
from tradingbot.workflow.prepare import SPLIT_POLICIES, PrepareParams
from tradingbot.workflow.watchlist import WatchlistError

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "workflow"


def _date(s: str) -> date:
    return date.fromisoformat(s)


def _equity(args) -> float:
    if args.equity_usd is not None:
        return args.equity_usd
    return args.equity_sek / FX_RATE_PILOT


def _print_result(res, show_report: bool) -> None:
    if show_report:
        print(res.report)
    c = res.summary["counts"]
    print(
        f"\n[klart] {res.summary['asof']} -> {res.summary['decision_session']}: "
        f"{c['accepted']}/{c['symbols']} serier, {c['leaders']} ledare, {c['setups']} setups, "
        f"{c['sized_plans']} planer, {c['errors']} fel. Läge {res.summary['mode']}.",
        file=sys.stderr,
    )
    print(f"[klart] körkatalog: {res.run_dir}", file=sys.stderr)


def cmd_demo(args) -> int:
    from tradingbot.workflow.synthetic import INDEX_SYMBOL, synthetic_market

    out = args.out or OUT / "demo" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    sessions = [
        d.date()
        for d in trading_sessions("XNYS", args.asof - timedelta(days=10 + 2 * args.days), args.asof)
    ]
    days = sessions[-args.days :]
    market = synthetic_market(args.asof, n_stocks=args.n_stocks)
    cfg = WorkflowConfig(equity_usd=_equity(args), index_symbol=INDEX_SYMBOL)
    for i, d in enumerate(days):
        res = run_daily(market, d, cfg, out)
        _print_result(res, show_report=(i == len(days) - 1))
    return 0


def cmd_daily(args) -> int:
    symbols = None
    grade = "local_store_unverified"
    if args.register:
        from tradingbot.workflow.register import latest_register, load_register

        d = latest_register(args.out or OUT) if args.register == "latest" else Path(args.register)
        if d is None:
            print("Inget register hittat; kör 'register' först.", file=sys.stderr)
            return 2
        reg, _ = load_register(d)
        symbols = list(reg.loc[reg["include"], "symbol"])
        grade = GRADE_CURRENT_LISTING
    if args.index:
        symbols = None if symbols is None else [*symbols, args.index]
    market = StoreMarketData(args.data_dir, args.source, symbols, universe_grade=grade)
    cfg = WorkflowConfig(
        equity_usd=_equity(args),
        index_symbol=args.index,
        regime_gate=args.regime_gate,
        prepare=replace(PrepareParams(), split_policy=args.split_policy),
    )
    try:
        res = run_daily(market, args.asof, cfg, args.out or OUT)
    except WatchlistError as e:
        print(
            f"Avbrutet: {e}. Använd en annan --out för omkörning av äldre dagar.", file=sys.stderr
        )
        return 2
    _print_result(res, show_report=not args.quiet)
    return 0


def cmd_register(args) -> int:
    from tradingbot.workflow.register import build_register, coverage, save_register

    reg, meta = build_register(args.snapshots, args.alpaca_source)
    d = save_register(reg, meta, args.out or OUT)
    print(json.dumps(meta["counts"], indent=2))
    if args.coverage_source:
        print(
            "täckning:", json.dumps(coverage(reg, args.data_dir, args.coverage_source, args.asof))
        )
    print(f"[klart] register: {d} ({meta['universe_grade']})", file=sys.stderr)
    return 0


def cmd_fetch(args) -> int:
    from tradingbot.data.store import ParquetStore
    from tradingbot.workflow.fetch import plan_fetch, run_fetch
    from tradingbot.workflow.register import latest_register, load_register

    d = latest_register(args.out or OUT) if args.register == "latest" else Path(args.register)
    if d is None:
        print("Inget register hittat; kör 'register' först.", file=sys.stderr)
        return 2
    reg, _ = load_register(d)
    symbols = [*args.index, *reg.loc[reg["include"], "symbol"]]
    progress = (args.out or OUT) / "fetch" / "progress.jsonl"
    plan = plan_fetch(symbols, args.source, args.start, args.end, progress, args.max_symbols)
    print(json.dumps(plan.summary(), indent=2))
    est = len(plan.todo) * args.min_interval / 60
    print(
        f"Uppskattad tid: >= {est:.1f} min vid {args.min_interval}s mellan anrop.", file=sys.stderr
    )
    if not args.execute:
        print(
            "Torrkörning. Inget hämtat. Lägg till --execute (kräver godkännande).", file=sys.stderr
        )
        return 0
    from tradingbot.data.pipeline import get_provider

    counts = run_fetch(
        plan,
        get_provider(args.source),
        ParquetStore(args.data_dir),
        min_interval=args.min_interval,
        on_progress=lambda r: print(f"{r['symbol']}: {r['status']}", file=sys.stderr),
    )
    print(json.dumps(counts))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def equity(p):
        p.add_argument("--equity-sek", type=float, default=EQUITY_START_SEK, help="D-008 default")
        p.add_argument("--equity-usd", type=float, default=None, help="overrides --equity-sek")

    p = sub.add_parser("demo", help="synthetic market -> report")
    p.add_argument("--asof", type=_date, default=date(2026, 12, 18))
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--n-stocks", type=int, default=300)
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--equity-sek", type=float, default=EQUITY_START_SEK)
    p.add_argument("--equity-usd", type=float, default=50_000.0, help="demo default 50 000")
    p.set_defaults(fn=cmd_demo)

    p = sub.add_parser("daily", help="stored daily bars -> report")
    p.add_argument("--asof", type=_date, required=True, help="last completed session (D)")
    p.add_argument("--source", default="alpaca")
    p.add_argument("--data-dir", type=Path, default=DATA)
    p.add_argument(
        "--register", default=None, help="'latest' or a register dir; default: all stored"
    )
    p.add_argument("--index", default=None, help="index/ETF symbol for market context, e.g. SPY")
    p.add_argument(
        "--regime-gate", default=None, help="scanner.regime variant; default report only"
    )
    p.add_argument("--split-policy", choices=SPLIT_POLICIES, default="require")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--quiet", action="store_true")
    equity(p)
    p.set_defaults(fn=cmd_daily)

    p = sub.add_parser("register", help="instrument register from U0 snapshots (no network)")
    p.add_argument("--snapshots", type=Path, default=DATA / "snapshots")
    p.add_argument("--alpaca-source", default=None, help="e.g. alpaca_assets_paper")
    p.add_argument("--coverage-source", default=None, help="report store coverage for this source")
    p.add_argument("--data-dir", type=Path, default=DATA)
    p.add_argument("--asof", type=_date, default=None)
    p.add_argument("--out", type=Path, default=None)
    p.set_defaults(fn=cmd_register)

    p = sub.add_parser("fetch", help="resumable bulk ingest (dry run unless --execute)")
    p.add_argument("--register", default="latest")
    p.add_argument("--source", default="alpaca")
    p.add_argument("--start", type=_date, required=True)
    p.add_argument("--end", type=_date, required=True)
    p.add_argument("--index", nargs="*", default=["SPY", "QQQ", "IWM"])
    p.add_argument("--max-symbols", type=int, default=None)
    p.add_argument("--min-interval", type=float, default=0.35)
    p.add_argument("--data-dir", type=Path, default=DATA)
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--execute", action="store_true")
    p.set_defaults(fn=cmd_fetch)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
