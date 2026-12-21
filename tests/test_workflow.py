"""Daily workflow (src/tradingbot/workflow): unit tests per step plus one end-to-end run on
the synthetic market. These are technical tests on synthetic data, never a validation of
the method."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from tradingbot.data.providers.base import MarketDataProvider, RawBars
from tradingbot.data.snapshots import SnapshotStore, snapshot_alpaca_assets, snapshot_nasdaq
from tradingbot.data.store import ParquetStore
from tradingbot.scanner.features import compute_features
from tradingbot.workflow import watchlist as wl
from tradingbot.workflow.daily import (
    WorkflowConfig,
    analyse,
    append_chained,
    classify_mode,
    next_session,
    run_daily,
    verify_chain,
)
from tradingbot.workflow.fetch import plan_fetch, read_progress, run_fetch
from tradingbot.workflow.marketdata import GRADE_CURRENT_LISTING, FrameMarketData
from tradingbot.workflow.plans import PlanParams, plan_for, portfolio_check
from tradingbot.workflow.prepare import PrepareParams, prepare_series, with_next_session
from tradingbot.workflow.register import (
    build_register,
    latest_register,
    load_register,
    save_register,
)
from tradingbot.workflow.setups import (
    EP,
    FEATURE_TAIL,
    PARABOLIC_LONG,
    PARABOLIC_SHORT,
    Setup,
    SetupParams,
    breakout_row,
    detect_ep,
    detect_parabolic_long,
    detect_parabolic_short,
)
from tradingbot.workflow.synthetic import INDEX_SYMBOL, synthetic_market

from .test_snapshots import ASSETS, NASDAQ, FakeHttp, nasdaq_http

ASOF = date(2026, 12, 18)
NEXT = date(2026, 12, 21)
CREATED = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)  # injected clock -> never live_shadow


@pytest.fixture(scope="module")
def market():
    return synthetic_market(ASOF, n_stocks=60)


def cfg(**kw) -> WorkflowConfig:
    return WorkflowConfig(equity_usd=50_000, index_symbol=INDEX_SYMBOL, **kw)


# ------------------------------------------------------------------ calendar / prepare
def test_next_session_skips_weekend_and_rejects_non_sessions():
    assert next_session(ASOF) == NEXT
    with pytest.raises(ValueError):
        next_session(date(2026, 12, 19))  # Saturday


def test_prepare_rejects_with_explicit_reasons(market):
    p = PrepareParams()
    reasons = {
        s: prepare_series(s, market.bars(s), ASOF, p)[0].reason
        for s in ("XSTALE", "XSHORT", "XTHIN", "XSPLIT", "BRK0")
    }
    assert reasons == {
        "XSTALE": "stale_no_bar_on_asof",
        "XSHORT": "insufficient_history",
        "XTHIN": "illiquid",
        "XSPLIT": "splits_unknown",
        "BRK0": "",
    }
    st, _ = prepare_series("NONE", None, ASOF, p)
    assert st.reason == "no_data"


def test_infer_clean_split_policy(market):
    p = PrepareParams(split_policy="infer_clean")
    st, _ = prepare_series("XSPLIT", market.bars("XSPLIT"), ASOF, p)
    assert st.reason == "split_like_jump_unknown_splits"  # a 4:1 jump is never assumed away
    clean = market.bars("S001")
    clean["split_ratio"] = np.nan
    st, df = prepare_series("S001", clean, ASOF, p)
    assert st.accepted and "splits_assumed_none" in st.flags
    assert df["split_ratio"].eq(1.0).all()
    with pytest.raises(ValueError):
        prepare_series("S001", clean, ASOF, PrepareParams(split_policy="guess"))


def test_bars_after_asof_are_cut(market):
    df = market.bars("BRK0")
    earlier = date(2026, 12, 16)
    st, cut = prepare_series("BRK0", df, earlier, PrepareParams())
    assert st.accepted and st.dropped_after_asof == 2
    assert pd.Timestamp(cut["date"].iloc[-1]).date() == earlier


# ------------------------------------------------------------------ setups
def test_feature_tail_gives_the_same_decision_row(market):
    df = market.bars("BRK1")
    full = compute_features(with_next_session(df, NEXT)).iloc[-1]
    from tradingbot.scanner.rules import Thresholds

    tail = breakout_row(df, NEXT, Thresholds())
    assert len(df) > FEATURE_TAIL
    for col in (
        "prior_move_pct",
        "consol_days",
        "consol_tightness",
        "consol_depth",
        "sma50_slope",
        "consol_closes_below_sma20",
        "adr20",
    ):
        assert tail[col] == pytest.approx(full[col], rel=1e-9), col
    assert bool(tail["is_candidate"])


def test_placeholder_bar_is_never_read(market):
    df = market.bars("BRK0")
    a = with_next_session(df, NEXT)
    b = a.copy()
    b.loc[b.index[-1], ["open", "high", "low", "close"]] = [1e6, 1e6, 1e6, 1e6]
    fa, fb = compute_features(a).iloc[-1], compute_features(b).iloc[-1]
    assert fa["prior_move_pct"] == fb["prior_move_pct"] and fa["close_prev"] == fb["close_prev"]


def test_ep_and_parabolic_detectors(market):
    p = SetupParams()
    ep = detect_ep(market.bars("EP0"), ASOF, NEXT, p)
    assert ep is not None and ep.setup == EP and ep.metrics["gap"] >= 0.10
    assert {"catalyst_unverified", "gap_day_orh_passed"} <= set(ep.flags)
    ps = detect_parabolic_short(market.bars("PAR0"), ASOF, NEXT, p)
    assert ps is not None and ps.setup == PARABOLIC_SHORT and not ps.executable
    assert "short_on_isk_unverified_q012" in ps.flags and ps.targets["sma20"] < ps.entry_ref
    pl = detect_parabolic_long(market.bars("DROP0"), ASOF, NEXT, p)
    assert pl is not None and pl.setup == PARABOLIC_LONG and not pl.executable
    for sym in ("S000", "S001", "S002", "BRK0"):
        df = market.bars(sym)
        assert detect_ep(df, ASOF, NEXT, p) is None
        assert detect_parabolic_short(df, ASOF, NEXT, p) is None


# ------------------------------------------------------------------ plans
def _setup(entry=100.0, stop=90.0, adr=0.05, executable=True) -> Setup:
    return Setup("T", "breakout", "long", NEXT, ASOF, entry, stop, adr, executable)


def test_plan_stop_is_capped_by_adr_and_sized():
    p = PlanParams(equity_usd=50_000, slippage=0.0)
    x = plan_for(_setup(stop=90.0, adr=0.05), p)
    assert x["stop"] == pytest.approx(95.0) and x["stop_capped_by_adr"]
    assert x["status"] == "sized" and x["risk_usd"] <= 50_000 * 0.005 + 1e-9
    y = plan_for(_setup(stop=97.0, adr=0.05), p)
    assert y["stop"] == 97.0 and not y["stop_capped_by_adr"]
    assert plan_for(_setup(stop=101.0), p)["status"] == "stop_invalid"
    assert plan_for(_setup(executable=False), p)["status"] == "reference_only"


def test_portfolio_check_respects_position_and_risk_limits():
    p = PlanParams(equity_usd=50_000)
    plans = [
        {"ticker": f"T{i}", "status": "sized", "risk_pct": 0.005, "score": 90 - i} for i in range(6)
    ]
    portfolio_check(plans, p)
    assert [x["portfolio"] for x in plans] == ["within_limits"] * 4 + ["over_max_positions"] * 2
    big = [
        {"ticker": f"T{i}", "status": "sized", "risk_pct": 0.03, "score": 50 - i} for i in range(2)
    ]
    portfolio_check(big, p)
    assert [x["portfolio"] for x in big] == ["within_limits", "over_open_risk"]


# ------------------------------------------------------------------ watchlist
def test_watchlist_adds_keeps_expires_and_refuses_going_back():
    s0 = wl.load(None)
    s1, ch = wl.update(
        s0,
        date(2026, 12, 1),
        {"A": ["leader"], "B": ["breakout"]},
        wl.WatchParams(expire_sessions=2),
    )
    assert ch["added"] == ["A", "B"]
    s2, ch = wl.update(s1, date(2026, 12, 3), {"A": ["leader"]}, wl.WatchParams(expire_sessions=2))
    assert ch["kept_idle"] == ["B"] and s2["entries"]["A"]["times_qualified"] == 2
    s3, ch = wl.update(s2, date(2026, 12, 4), {}, wl.WatchParams(expire_sessions=2))
    assert ch["removed"] == ["B"] and "A" in s3["entries"]
    with pytest.raises(wl.WatchlistError):
        wl.update(s3, date(2026, 12, 2), {}, wl.WatchParams())


# ------------------------------------------------------------------ register
def test_register_from_snapshots(tmp_path: Path):
    warrant = b"ABCW|ABC Corp - Warrant|G|N|N|100|N|N\n"
    nasdaq = NASDAQ.replace(b"ZZZZ|", warrant + b"ZZZZ|", 1)
    snaps = SnapshotStore(tmp_path / "snapshots")
    t = datetime(2026, 11, 1, 23, 30, tzinfo=UTC)
    snapshot_nasdaq(snaps, http_get=nasdaq_http(nasdaq=nasdaq), now=t)
    reg, meta = build_register(tmp_path / "snapshots")
    assert meta["universe_grade"] == GRADE_CURRENT_LISTING
    assert set(reg.loc[reg["include"], "symbol"]) == {"AAPL", "MSFT", "A", "BRK.B"}
    assert (
        dict(zip(reg["symbol"], reg["exclude_reason"], strict=True))["ABCW"] == "non_common_by_name"
    )
    assert meta["counts"]["excluded_by_reason"] == {
        "etf": 1,
        "non_common_by_name": 1,
        "test_issue": 1,
    }
    d = save_register(reg, meta, tmp_path / "wf", now=t)
    d2 = save_register(reg, meta, tmp_path / "wf", now=t)
    assert d != d2 and latest_register(tmp_path / "wf") == d2  # never overwritten
    back, m = load_register(d)
    pd.testing.assert_frame_equal(back, reg)

    url = "https://paper-api.alpaca.markets/v2/assets?asset_class=us_equity"
    snapshot_alpaca_assets(
        snaps, http_get=FakeHttp({url: (200, {}, ASSETS)}), now=t, api_key="k", secret_key="s"
    )
    reg2, _ = build_register(tmp_path / "snapshots", "alpaca_assets_paper")
    assert set(reg2.loc[reg2["include"], "symbol"]) == {"AAPL"}


# ------------------------------------------------------------------ fetch
class FakeProvider(MarketDataProvider):
    name = "fake"
    adjustment_method = "none"

    def __init__(self, market, fail=()):
        self.market, self.fail, self.calls = market, set(fail), []

    def fetch_daily(self, ticker, start, end):
        self.calls.append(ticker)
        if ticker in self.fail:
            raise RuntimeError("boom")
        df = self.market.bars(ticker)
        return RawBars(source=self.name, ticker=ticker, frame=df, provider_version="fake-1")

    def normalize(self, raw):
        df = raw.frame.copy()
        df["source"] = self.name
        return df


def test_fetch_is_resumable_records_errors_and_paces(tmp_path: Path, market):
    prog = tmp_path / "progress.jsonl"
    store = ParquetStore(tmp_path / "data")
    syms = ["S000", "S001", "BAD", "S002", "S000"]
    plan = plan_fetch(syms, "fake", date(2025, 1, 1), ASOF, prog)
    assert plan.todo == ["S000", "S001", "BAD", "S002"]
    sleeps = []
    prov = FakeProvider(market, fail={"BAD"})
    counts = run_fetch(plan, prov, store, min_interval=1.0, sleep=sleeps.append, clock=lambda: 0.0)
    assert counts == {"ok": 3, "empty": 0, "error": 1} and len(sleeps) == 3
    assert store.read_processed("fake", "S001")["date"].iloc[-1] == ASOF
    again = plan_fetch(syms, "fake", date(2025, 1, 1), ASOF, prog)
    assert again.todo == ["BAD"] and len(again.done) == 3  # only the failure is retried
    with prog.open("a") as fh:
        fh.write('{"torn')  # crash mid-write must not break resume
    assert len(read_progress(prog)) == 4
    other = plan_fetch(syms, "fake", date(2025, 1, 1), date(2026, 12, 17), prog, max_symbols=2)
    assert other.todo == ["S000", "S001"]  # a different range is a different job


# ------------------------------------------------------------------ end to end
def test_end_to_end_report_and_reproducibility(tmp_path: Path, market):
    r1 = run_daily(market, ASOF, cfg(), tmp_path / "a", created_at=CREATED)
    r2 = run_daily(market, ASOF, cfg(), tmp_path / "b", created_at=CREATED)
    s = r1.summary
    assert s["decision_session"] == NEXT.isoformat() and s["mode"] == "test_not_live"
    assert s["universe_grade"] == "synthetic" and s["small_universe"]  # 60 < 200
    for h in (
        "Marknadsläge",
        "Momentumledare",
        "Setups och preliminära planer",
        "Bevakningslista",
        "Avvisningar",
        "Datakvalitet",
        "Funktionsstatus",
        "SYNTETISK DATA",
    ):
        assert h in r1.report, h
    plans = r1.tables["plans"]
    found = set(zip(plans["ticker"], plans["setup"], strict=True))
    assert {
        ("BRK0", "breakout"),
        ("BRK1", "breakout"),
        ("BRK2", "breakout"),
        ("EP0", EP),
        ("EP1", EP),
        ("PAR0", PARABOLIC_SHORT),
        ("DROP0", PARABOLIC_LONG),
    } <= found
    assert not any(t.startswith("X") for t, _ in found)
    assert set(plans.loc[plans["setup"] == PARABOLIC_SHORT, "status"]) == {"reference_only"}
    within = plans[plans["portfolio"] == "within_limits"]
    assert len(within) <= 4 and within["risk_pct"].sum() <= 0.04 + 1e-12
    dq = r1.tables["data_quality"].set_index("symbol")["reason"]
    assert dq["XSTALE"] == "stale_no_bar_on_asof" and dq["XSPLIT"] == "splits_unknown"
    # reproducible: same input + config -> same fingerprint and the same tables
    assert s["input_fingerprint"] == r2.summary["input_fingerprint"]
    pd.testing.assert_frame_equal(r1.tables["plans"], r2.tables["plans"])
    pd.testing.assert_frame_equal(r1.tables["leaders"], r2.tables["leaders"])
    # stored artefacts
    d = r1.run_dir
    for f in (
        "report.md",
        "summary.json",
        "plans.parquet",
        "leaders.parquet",
        "data_quality.parquet",
        "watchlist.json",
    ):
        assert (d / f).exists(), f
    assert (
        json.loads((d / "summary.json").read_text())["capabilities"]["setup_parabolic_short"][
            "status"
        ]
        == "signal_only"
    )
    log = tmp_path / "a" / "shadow" / "not_live.jsonl"
    shadow = [json.loads(x) for x in log.read_text().splitlines()]
    assert shadow and {x["mode"] for x in shadow} == {"test_not_live"}
    assert not (tmp_path / "a" / "shadow" / "live_shadow.jsonl").exists()
    assert verify_chain(log)
    # nothing is execution-ready; partial setups are review-only, signal-only are references
    assert not plans["execution_ready"].any()
    grades = dict(zip(plans["setup"], plans["plan_grade"], strict=False))
    assert grades["breakout"] == "review_only_partial"
    assert grades[EP] == "review_only_partial"
    assert grades[PARABOLIC_SHORT] == grades[PARABOLIC_LONG] == "reference_only"
    assert set(plans.loc[plans["plan_grade"] == "reference_only", "status"]) == {"reference_only"}
    assert "Ingen plan i denna rapport är exekveringsklar" in r1.report
    assert "PARTIELL, ej exekveringsklar" in r1.report
    assert "ENDAST SIGNAL, ej exekveringsklar" in r1.report
    assert "TEST – syntetisk data" in r1.report
    # the same day again into the same output: the watchlist refuses, nothing is overwritten
    with pytest.raises(wl.WatchlistError):
        run_daily(market, ASOF, cfg(), tmp_path / "a", created_at=CREATED)


def test_future_bars_do_not_change_a_past_decision(market):
    """Deciding on D with the full series equals deciding with series that end on D."""
    d = date(2026, 12, 16)
    cut = FrameMarketData({s: market.bars(s)[lambda x: x["date"] <= d] for s in market.symbols()})
    a, b = analyse(market, d, cfg()), analyse(cut, d, cfg())
    pd.testing.assert_frame_equal(a["plans"], b["plans"])
    pd.testing.assert_frame_equal(a["leaders"], b["leaders"])
    assert a["context"] == b["context"]


def test_mode_cannot_be_live_by_injection_synthetic_data_or_replay():
    ny = ZoneInfo("America/New_York")
    real = "local_store_unverified"

    def mode(y, m, d, hh, mm, grade=real, injected=False):
        wall = datetime(y, m, d, hh, mm, tzinfo=ny)
        return classify_mode(wall, ASOF, NEXT, grade, injected)

    assert mode(2026, 12, 18, 15, 59) == "provisional_before_close"
    assert mode(2026, 12, 18, 16, 0) == "live_shadow"
    assert mode(2026, 12, 21, 9, 29) == "live_shadow"
    assert mode(2026, 12, 21, 9, 30) == "replay"
    assert mode(2027, 3, 1, 8, 0) == "replay"  # a past day re-run later is always replay
    assert mode(2026, 12, 20, 12, 0, grade="synthetic") == "test_not_live"
    assert mode(2026, 12, 20, 12, 0, injected=True) == "test_not_live"


def test_shadow_log_chain_detects_edits(tmp_path: Path):
    log = tmp_path / "x.jsonl"
    append_chained(log, [{"a": 1}, {"a": 2}])
    append_chained(log, [{"a": 3}])
    assert verify_chain(log)
    lines = log.read_text().splitlines()
    log.write_text("\n".join([lines[0], lines[1].replace('"a": 2', '"a": 9'), lines[2]]) + "\n")
    assert not verify_chain(log)


def test_regime_gate_reported(tmp_path: Path, market):
    late = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
    r = run_daily(market, ASOF, cfg(regime_gate="close_above_sma20"), tmp_path, created_at=late)
    assert r.summary["mode"] == "test_not_live"
    assert r.summary["market_context"]["variants"]["close_above_sma20"] is True
    assert "blocked_by_regime" not in set(r.tables["plans"]["status"])


def test_cli_demo_runs(tmp_path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "qulla", Path(__file__).parents[1] / "scripts" / "qulla.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["demo", "--n-stocks", "30", "--out", str(tmp_path)]) == 0
    assert len(list((tmp_path / "runs").glob("*/*/report.md"))) == 1
    assert (
        mod.main(["fetch", "--start", "2025-01-01", "--end", "2026-12-18", "--out", str(tmp_path)])
        == 2
    )  # no register


def test_store_adapter_reports_missing_symbols_as_no_data(tmp_path: Path, market):
    from tradingbot.workflow.marketdata import StoreMarketData

    store = ParquetStore(tmp_path)
    prov = FakeProvider(market)
    run_fetch(
        plan_fetch(["S000", "S001"], "fake", date(2025, 1, 1), ASOF, tmp_path / "p.jsonl"),
        prov,
        store,
        min_interval=0,
    )
    m = StoreMarketData(tmp_path, "fake", ["S000", "S001", "GONE"])
    a = analyse(m, ASOF, WorkflowConfig(equity_usd=10_000))
    st = a["statuses"].set_index("symbol")["reason"]
    assert st["GONE"] == "no_data" and st["S000"] == "" and len(a["errors"]) == 0


def _cli():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "qulla_cli", Path(__file__).parents[1] / "scripts" / "qulla.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_fetch_dry_run_sample_and_call_cap(tmp_path: Path):
    mod = _cli()
    syms = [f"T{i:03d}" for i in range(200)]
    a = mod.sample_symbols(syms, 50, 1)
    assert a == mod.sample_symbols(list(reversed(syms)), 50, 1) and len(a) == 50
    assert a != mod.sample_symbols(syms, 50, 2)
    f = tmp_path / "syms.txt"
    f.write_text("\n".join(syms[:70]) + "\n# comment\n")
    base = ["fetch", "--start", "2025-06-01", "--end", "2026-12-18", "--out", str(tmp_path)]
    assert mod.main([*base, "--symbols-file", str(f)]) == 0  # dry run, no provider built
    plan = json.loads((tmp_path / "fetch" / "last_plan.json").read_text())
    assert plan["to_fetch"] == 73 and plan["todo"][:3] == ["SPY", "QQQ", "IWM"]
    # --execute over the cap is refused before any provider or network is touched
    assert mod.main([*base, "--symbols-file", str(f), "--execute"]) == 3
    assert not (tmp_path / "fetch" / "progress.jsonl").exists()
