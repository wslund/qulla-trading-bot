"""R-001: scripts/run_trades.py writes machine-readable safety fields next to its free-text
note. Synthetic series in a temporary data dir; no network, no keys; the trade calculations
are compared against run_ticker on the same data."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd

from scripts.run_trades import FUNCTION_TEST_NOTE, PILOT_NOT_PIT_REASON, main, safety_fields
from tradingbot.backtesting.trades import ExitParams, run_ticker, summarize
from tradingbot.data.schema import FetchMeta
from tradingbot.data.store import ParquetStore
from tradingbot.risk.costs import IBKR_TIERED, CostParams
from tradingbot.risk.sizing import RiskApprover, RiskParams, account_from_sek
from tradingbot.scanner.pipeline import build_candidates, build_features, read_candidates
from tradingbot.signals.daily_trigger import TriggerParams
from tradingbot.signals.state import SetupRegistry

from .test_portfolio import universe
from .test_trades import RISE_THEN_FADE

SAFETY = {
    "valid_for_evaluation": False,
    "invalid_reasons": ["pilot_universe_not_point_in_time"],
    "universe_grade": "pilot",
    "pit_verified": False,
    "point_in_time": False,
}


def _store_with(tmp_path, series: pd.DataFrame, ticker: str) -> ParquetStore:
    store = ParquetStore(tmp_path)
    meta = FetchMeta(
        source="test",
        ticker=ticker,
        requested_start=series["date"].iloc[0],
        requested_end=series["date"].iloc[-1],
        fetched_at=datetime.now(UTC),
        provider_version="synthetic",
        adjustment_method="none",
        actual_start=series["date"].iloc[0],
        actual_end=series["date"].iloc[-1],
        rows=len(series),
        fetch_rows=len(series),
    )
    meta.quality_status = "OK"
    store.write_processed(meta, series)
    build_features(store, "test", ticker)
    build_candidates(store, "test", ticker)
    return store


def _run(tmp_path, ticker: str) -> dict:
    path = main(["--source", "test", "--tickers", ticker, "--equity-sek", "200000",
                 "--risk", "0.01", "--data-dir", str(tmp_path)])  # fmt: skip
    assert path.parent == tmp_path / "trades" / "test"
    return json.loads(path.read_text(encoding="utf-8"))


def test_safety_fields_constants_match_the_portfolio_vocabulary():
    assert safety_fields() == SAFETY
    assert PILOT_NOT_PIT_REASON == SAFETY["invalid_reasons"][0]
    assert FUNCTION_TEST_NOTE == "function test on pilot data (D-012); not evidence of edge"


def test_summary_carries_all_five_safety_fields_and_the_note_with_trades(tmp_path, capsys):
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    store = _store_with(tmp_path, series["AAA"], "AAA")
    summary = _run(tmp_path, "AAA")
    for key, value in SAFETY.items():
        assert summary[key] == value, key
    assert summary["note"] == FUNCTION_TEST_NOTE
    # existing fields and the trade calculation are what run_ticker produces on the same data
    costs = CostParams(commission=IBKR_TIERED, fx_mode="per_trade")
    risk = RiskParams(risk_per_trade=0.01, max_cost_to_risk=0.25)
    approver = RiskApprover(account_from_sek(200_000.0, costs), risk, costs)
    t, r, _ = run_ticker(
        store.read_processed("test", "AAA"),
        read_candidates(store, "test", "AAA"),
        approver,
        costs=costs,
        trigger=TriggerParams(slippage_bps=10.0),
        exits=ExitParams(),
        registry=SetupRegistry(),
    )
    ref = summarize(t, r)
    assert len(t) == 1
    for key in ("realistic", "counterfactual_reduced", "open_at_end", "rejections"):
        assert summary[key] == json.loads(json.dumps(ref[key], default=str)), key
    assert summary["params"]["trigger"]["slippage_bps"] == 10.0
    assert list((tmp_path / "trades" / "test").glob("*.trades.parquet"))
    assert summary["realistic"]["n"] == 1
    out = capsys.readouterr().out
    assert "valid_for_evaluation=False" in out and PILOT_NOT_PIT_REASON in out


def test_run_without_trades_is_still_invalid_for_evaluation(tmp_path):
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    flat = series["AAA"].copy()
    for col in ("open", "high", "low", "close"):
        flat[col] = 10.0  # no breakout, no candidates, no trades
    _store_with(tmp_path, flat, "AAA")
    summary = _run(tmp_path, "AAA")
    assert summary["realistic"] == {"n": 0} and summary["open_at_end"] == 0
    for key, value in SAFETY.items():
        assert summary[key] == value, key
    assert summary["note"] == FUNCTION_TEST_NOTE
    assert not list((tmp_path / "trades" / "test").glob("*.trades.parquet"))
