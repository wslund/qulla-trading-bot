"""U2B-FREE-3B-2: safety guards for reconstructed universes – evaluation refused, grade and
coverage exposed, sparse coverage invalidates evaluation. Synthetic data only."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from tradingbot.backtesting.portfolio import (
    RECONSTRUCTED_REASON,
    SPARSE_COVERAGE_REASON,
    run_portfolio,
)
from tradingbot.backtesting.report import build_report, render_text, write_run
from tradingbot.backtesting.universe import (
    EVALUATION,
    PILOT_NOT_PIT_REASON,
    RESEARCH,
    PilotUniverse,
    PointInTimeUniverse,
    UniverseError,
    classify_model,
    refuse_evaluation_if_reconstructed,
)
from tradingbot.data.universe_build import ModelPolicy, timeline_to_model
from tradingbot.data.universe_model import (
    OBSERVED,
    Instrument,
    Issue,
    Listing,
    TickerSpan,
    UniverseModel,
)
from tradingbot.data.universe_timeline import link_inventories

from .test_portfolio import params, universe
from .test_portfolio_universe import model_for
from .test_trades import RISE_THEN_FADE
from .test_universe_timeline import F1, F2, inv, ob

SP1, SP2 = date(2025, 11, 20), date(2026, 11, 20)
DN1, DN2 = date(2026, 3, 2), date(2026, 5, 20)


def recon_model(*, sparse: bool, tickers=("AAA",)) -> UniverseModel:
    d1, d2 = (SP1, SP2) if sparse else (DN1, DN2)
    invs = [
        inv(d1, F1, [ob(d1, F1, t, f"FIGI-{t}") for t in tickers]),
        inv(d2, F2, [ob(d2, F2, t, f"FIGI-{t}") for t in tickers]),
    ]
    tls, link = link_inventories(invs)
    model, _ = timeline_to_model(tls, link, ModelPolicy(allow_sparse=sparse))
    return model


# --- the guard ---------------------------------------------------------------------------------


def test_reconstructed_model_refuses_evaluation_and_allows_research():
    m = recon_model(sparse=True)
    with pytest.raises(UniverseError, match="reconstructed .*mode='evaluation' is refused"):
        PointInTimeUniverse(m, mode=EVALUATION)
    with pytest.raises(UniverseError):
        PointInTimeUniverse(m)  # evaluation is the default: still refused
    u = PointInTimeUniverse(m, mode=RESEARCH)
    d = u.describe()
    assert d["universe_grade"] == "reconstructed" and d["point_in_time"] is False
    assert d["grade_basis"] == "notes.label+version_prefix" and d["coverage"] == "sparse"
    assert d["pit_verified"] is False and d["label"] == "effective_dated_reconstructed"
    assert u.members(SP1).tickers == ("AAA",)


def test_guard_holds_on_either_mark_alone_and_not_via_knowledge_at():
    m = recon_model(sparse=False)
    # notes lost but version prefix kept → still reconstructed
    only_version = UniverseModel(
        m.version,
        m.instruments,
        m.listings,
        m.ticker_spans,
        m.identifiers,
        m.delistings,
        m.corporate_actions,
        notes="",
    )
    g = classify_model(only_version)
    assert g["universe_grade"] == "reconstructed" and g["grade_basis"] == "version_prefix"
    assert g["coverage"] is None  # unknown once the notes are gone – never assumed dense
    with pytest.raises(UniverseError):
        PointInTimeUniverse(only_version, mode=EVALUATION)
    # version renamed but notes kept → still reconstructed
    only_notes = UniverseModel(
        "hand-1",
        m.instruments,
        m.listings,
        m.ticker_spans,
        m.identifiers,
        m.delistings,
        m.corporate_actions,
        notes=m.notes,
    )
    assert classify_model(only_notes)["grade_basis"] == "notes.label"
    with pytest.raises(UniverseError):
        PointInTimeUniverse(only_notes, mode=EVALUATION)
    # knowledge_at is a members() argument; it cannot reach a universe that was never built
    u = PointInTimeUniverse(m, mode=RESEARCH)
    ms = u.members(DN1 + timedelta(days=3), knowledge_at=F2)
    assert u.describe()["universe_grade"] == "reconstructed" and ms.knowledge_gap == ms.facts_total
    # the standalone guard used by the engine
    with pytest.raises(UniverseError):
        refuse_evaluation_if_reconstructed({"universe_grade": "reconstructed"}, EVALUATION, "x")
    refuse_evaluation_if_reconstructed({"universe_grade": "reconstructed"}, RESEARCH, "x")
    refuse_evaluation_if_reconstructed({"universe_grade": "pit"}, EVALUATION, "x")


def test_engine_door_refuses_a_custom_universe_claiming_reconstructed_evaluation():
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])

    class Sneaky(PilotUniverse):  # a third-party Universe that bypasses PointInTimeUniverse
        def describe(self):
            return {**super().describe(), "universe_grade": "reconstructed", "mode": "evaluation"}

    with pytest.raises(UniverseError, match="refused"):
        run_portfolio(series, cands, params(), universe=Sneaky(series))


# --- grades --------------------------------------------------------------------------------------


def test_pilot_and_unlabelled_models_are_graded_without_pit_evidence():
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    pilot = PilotUniverse(series).describe()
    assert pilot["universe_grade"] == "pilot" and pilot["point_in_time"] is False
    assert pilot["pit_verified"] is False and pilot["coverage"] is None
    hand = model_for(series)  # U1B fixture: unlabelled, hand-built
    g = classify_model(hand)
    assert g == {
        "universe_grade": "pit",
        "grade_basis": "model_unlabelled",
        "label": None,
        "coverage": None,
        "point_in_time": True,
        "pit_verified": False,
    }
    u = PointInTimeUniverse(hand, mode=EVALUATION)  # unlabelled models still run in evaluation
    assert u.describe()["universe_grade"] == "pit" and u.describe()["pit_verified"] is False
    base = run_portfolio(series, cands, params())
    assert base.universe_audit["universe_grade"] == "pilot"
    assert base.universe_audit["valid_for_evaluation"] is False  # R-003: pilot never valid
    assert base.universe_audit["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
    pit = run_portfolio(series, cands, params(), universe=u)
    assert (
        pit.universe_audit["universe_grade"] == "pit"
        and pit.universe_audit["invalid_reasons"] == []
    )
    assert [t.to_row() for t in pit.trades] == [t.to_row() for t in base.trades]


# --- sparse coverage in a run --------------------------------------------------------------------


def _recon_for_series(series, *, sparse: bool) -> UniverseModel:
    """A reconstructed model that covers the synthetic series (so the run can trade)."""
    m = recon_model(sparse=sparse)
    first = min(pd_date(s) for s in series.values())
    m.listings = [
        Listing(
            "FIGI-AAA", "XNAS", first, None, OBSERVED, "policy:last_observation;observed_from=x", F1
        )
    ]
    m.ticker_spans = [TickerSpan("FIGI-AAA", "AAA", first, None, "massive:observed", F1)]
    m.instruments = [
        Instrument("FIGI-AAA", "Synthetic AAA", "common_stock", "US", "massive:observed", F1)
    ]
    return m


def pd_date(frame) -> date:
    import pandas as pd

    return pd.Timestamp(frame["date"].iloc[0]).date()


def test_sparse_reconstructed_research_run_completes_but_is_invalid_for_evaluation(tmp_path):
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    m = _recon_for_series(series, sparse=True)
    res = run_portfolio(series, cands, params(), universe=PointInTimeUniverse(m, mode=RESEARCH))
    ua = res.universe_audit
    assert len(res.trades) == 1  # technically a successful research run
    assert ua["universe_grade"] == "reconstructed" and ua["coverage"] == "sparse"
    assert ua["valid_for_evaluation"] is False
    assert ua["invalid_reasons"] == [RECONSTRUCTED_REASON, SPARSE_COVERAGE_REASON]  # D-027 + 3B-2
    rep = build_report(res)
    s = rep["summary"]
    assert (
        s["universe"]["universe_grade"] == "reconstructed" and s["universe"]["coverage"] == "sparse"
    )
    assert s["performance"]["valid_for_evaluation"] is False
    assert s["performance"]["invalid_reasons"] == [RECONSTRUCTED_REASON, SPARSE_COVERAGE_REASON]
    assert not rep["equity_curve"]["valid_for_evaluation"].any()
    text = render_text(s)
    assert "REKONSTRUERAT UNIVERSUM" in text and "täckning sparse" in text
    assert (
        "EJ GILTIG FÖR PRESTANDAUTVÄRDERING: universe_reconstructed, universe_sparse_coverage"
        in text
    )
    assert "grade=reconstructed" in text and "Slut-equity" not in text
    out = write_run(res, tmp_path, run_id="r", args={})
    cfg = json.loads((out / "config.json").read_text(encoding="utf-8"))
    assert (
        cfg["universe"]["universe_grade"] == "reconstructed"
        and cfg["universe"]["coverage"] == "sparse"
    )
    sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert sm["universe"]["pit_verified"] is False and sm["universe"]["grade_basis"]


def test_dense_reconstructed_research_run_has_no_sparse_reason_but_is_reconstructed():
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    m = _recon_for_series(series, sparse=False)
    res = run_portfolio(series, cands, params(), universe=PointInTimeUniverse(m, mode=RESEARCH))
    ua = res.universe_audit
    assert ua["coverage"] == "dense" and SPARSE_COVERAGE_REASON not in ua["invalid_reasons"]
    # D-027: dense coverage is not PIT verification – the grade alone invalidates
    assert ua["invalid_reasons"] == [RECONSTRUCTED_REASON] and not ua["valid_for_evaluation"]
    assert ua["universe_grade"] == "reconstructed"
    text = render_text(build_report(res)["summary"])
    assert "REKONSTRUERAT UNIVERSUM" in text
    assert "EJ GILTIG FÖR PRESTANDAUTVÄRDERING: universe_reconstructed" in text


# --- serialisation -------------------------------------------------------------------------------


def test_sparse_metadata_survives_write_and_read(tmp_path):
    m = recon_model(sparse=True)
    m.write(tmp_path)
    back = UniverseModel.read(tmp_path, m.version)
    assert back.notes == m.notes and back.version.endswith("-sparse")
    g = classify_model(back)
    assert g["universe_grade"] == "reconstructed" and g["coverage"] == "sparse"
    with pytest.raises(UniverseError):
        PointInTimeUniverse(back, mode=EVALUATION)
    assert PointInTimeUniverse(back, mode=RESEARCH).describe()["coverage"] == "sparse"
    man = json.loads((tmp_path / "universe" / m.version / "manifest.json").read_text())
    assert json.loads(man["notes"])["coverage"] == "sparse"


# --- U2B-FREE-4E: the dense reconstructed model (no -sparse suffix) ------------------------------


def _dense_recon_no_suffix(series) -> UniverseModel:
    """Like the real massive-recon-…-last_observation: six-dates-dense, no sparse suffix."""
    m = _recon_for_series(series, sparse=False)
    assert m.version.startswith("massive-recon-") and not m.version.endswith("-sparse")
    assert (
        json.loads(m.notes)["coverage"] == "dense" and json.loads(m.notes)["point_in_time"] is False
    )
    return m


def test_dense_reconstructed_model_is_refused_for_evaluation_without_sparse_suffix(tmp_path):
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    m = _dense_recon_no_suffix(series)
    with pytest.raises(UniverseError, match="reconstructed .*mode='evaluation' is refused"):
        PointInTimeUniverse(m, mode=EVALUATION)
    with pytest.raises(UniverseError):
        PointInTimeUniverse(m)  # default mode is evaluation
    u = PointInTimeUniverse(m, mode=RESEARCH)
    d = u.describe()
    assert d["universe_grade"] == "reconstructed" and d["coverage"] == "dense"
    assert d["pit_verified"] is False and d["point_in_time"] is False
    # the guard rests on the label/prefix, never on the suffix: strip the notes, keep the prefix
    bare = UniverseModel(m.version, m.instruments, m.listings, m.ticker_spans, m.identifiers,
                         m.delistings, m.corporate_actions, notes="")  # fmt: skip
    with pytest.raises(UniverseError):
        PointInTimeUniverse(bare, mode=EVALUATION)
    res = run_portfolio(series, cands, params(), universe=u)
    ua = res.universe_audit
    assert ua["universe_grade"] == "reconstructed" and ua["coverage"] == "dense"
    assert ua["pit_verified"] is False if "pit_verified" in ua else True
    rep = build_report(res)
    s = rep["summary"]
    assert s["universe"]["universe_grade"] == "reconstructed"
    assert s["universe"]["pit_verified"] is False and s["universe"]["point_in_time"] is False
    text = render_text(s)
    assert "REKONSTRUERAT UNIVERSUM" in text and "aldrig utvärdering" in text
    assert "grade=reconstructed" in text and "point_in_time=False" in text
    out = write_run(res, tmp_path, run_id="dense", args={})
    cfg = json.loads((out / "config.json").read_text(encoding="utf-8"))
    assert cfg["universe"]["universe_grade"] == "reconstructed"
    sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert sm["universe"]["pit_verified"] is False


def test_dense_reconstructed_research_run_is_invalid_for_evaluation_by_grade_alone(tmp_path):
    """D-027: the former xfail. Research allowed, never valid for evaluation, machine-readable
    reason everywhere, trades untouched."""
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    m = _dense_recon_no_suffix(series)
    with pytest.raises(UniverseError):
        PointInTimeUniverse(m, mode=EVALUATION)
    res = run_portfolio(series, cands, params(), universe=PointInTimeUniverse(m, mode=RESEARCH))
    ua = res.universe_audit
    assert ua["valid_for_evaluation"] is False and ua["invalid_reasons"] == [RECONSTRUCTED_REASON]
    assert ua["pit_verified"] is False if "pit_verified" in ua else True
    rep = build_report(res)
    s = rep["summary"]
    assert s["performance"]["valid_for_evaluation"] is False
    assert s["performance"]["invalid_reasons"] == [RECONSTRUCTED_REASON]
    assert not rep["equity_curve"]["valid_for_evaluation"].any()
    text = render_text(s)
    assert "EJ GILTIG FÖR PRESTANDAUTVÄRDERING: universe_reconstructed" in text
    assert "REKONSTRUERAT UNIVERSUM" in text and "Slut-equity" not in text
    out = write_run(res, tmp_path, run_id="d027", args={})
    sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert sm["performance"]["valid_for_evaluation"] is False
    assert sm["performance"]["invalid_reasons"] == [RECONSTRUCTED_REASON]
    assert sm["universe"]["pit_verified"] is False and sm["universe"]["coverage"] == "dense"
    cfg = json.loads((out / "config.json").read_text(encoding="utf-8"))
    assert cfg["universe"]["universe_grade"] == "reconstructed"
    assert cfg["universe"]["point_in_time"] is False
    # the audit changes the status only: same trades as the pilot universe on the same data
    pilot = run_portfolio(series, cands, params())
    assert len(res.trades) == len(pilot.trades) == 1
    assert [(x.ticker, x.entry_date, x.exit_date) for x in res.trades] == [
        (x.ticker, x.entry_date, x.exit_date) for x in pilot.trades
    ]
    assert pilot.universe_audit["valid_for_evaluation"] is False  # R-003
    assert pilot.universe_audit["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
    assert RECONSTRUCTED_REASON not in pilot.universe_audit["invalid_reasons"]


def test_pit_and_pilot_universes_do_not_get_the_reconstructed_reason():
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    m = model_for(series)  # unlabelled model: graded without PIT evidence, not reconstructed
    assert classify_model(m)["universe_grade"] != "reconstructed"
    res = run_portfolio(series, cands, params(), universe=PointInTimeUniverse(m, mode=EVALUATION))
    assert RECONSTRUCTED_REASON not in res.universe_audit["invalid_reasons"]
    res_p = run_portfolio(series, cands, params(), universe=PilotUniverse(list(series)))
    assert RECONSTRUCTED_REASON not in res_p.universe_audit["invalid_reasons"]
    assert res_p.universe_audit["invalid_reasons"] == [PILOT_NOT_PIT_REASON]  # R-003
    # a PIT-graded model gets neither reason
    assert PILOT_NOT_PIT_REASON not in res.universe_audit["invalid_reasons"]
    assert res.universe_audit["valid_for_evaluation"] is True


# --- R-003: pilot portfolios are never valid evaluations ----------------------------------------


def test_pilot_portfolio_is_a_function_test_never_a_valid_evaluation(tmp_path):
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    default = run_portfolio(series, cands, params())  # engine default universe
    explicit = run_portfolio(series, cands, params(), universe=PilotUniverse(list(series)))
    for res in (default, explicit):
        ua = res.universe_audit
        assert ua["universe_grade"] == "pilot" and ua["valid_for_evaluation"] is False
        assert ua["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
        assert ua["point_in_time"] is False and ua["pit_verified"] is False
        rep = build_report(res)
        s = rep["summary"]
        assert s["performance"]["valid_for_evaluation"] is False
        assert s["performance"]["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
        assert s["universe"]["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
        assert not rep["equity_curve"]["valid_for_evaluation"].any()
        text = render_text(s)
        assert "EJ GILTIG FÖR PRESTANDAUTVÄRDERING: pilot_universe_not_point_in_time" in text
        assert "Slut-equity" not in text and "REKONSTRUERAT UNIVERSUM" not in text
    # trades, rejections, capital and performance numbers are what they were (status only)
    assert [(x.ticker, x.entry_date, x.exit_date, x.pnl_net_usd) for x in default.trades] == [
        (x.ticker, x.entry_date, x.exit_date, x.pnl_net_usd) for x in explicit.trades
    ]
    assert len(default.trades) == 1 and default.account.equity_usd == explicit.account.equity_usd
    perf = build_report(default)["summary"]["performance"]["all_trades"]
    assert perf["n"] == 1 and perf["sum_net_usd"] == pytest.approx(default.trades[0].pnl_net_usd)
    out = write_run(default, tmp_path, run_id="pilot", args={})
    sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert sm["performance"]["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
    assert sm["universe"]["universe_grade"] == "pilot" and sm["universe"]["pit_verified"] is False


def test_pilot_run_without_trades_and_with_quality_fail_lists_each_reason_once():
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    for s in series.values():
        i0 = int(s.index[s["date"] == t0][0])
        flat = float(s.loc[i0 - 1, "close"])
        s.loc[i0:, ["open", "high", "low", "close", "adj_close"]] = flat
    res = run_portfolio(series, cands, params())
    assert len(res.trades) == 0
    assert res.universe_audit["invalid_reasons"] == [PILOT_NOT_PIT_REASON]
    # quality FAIL on top: both reasons, no duplicates
    qfail = PilotUniverse(list(series))
    qfail.quality = lambda bars: [Issue("FAIL", "listings", "synthetic")]  # type: ignore[method-assign]
    res2 = run_portfolio(series, cands, params(), universe=qfail)
    reasons = res2.universe_audit["invalid_reasons"]
    assert sorted(reasons) == sorted(["universe_quality_fail", PILOT_NOT_PIT_REASON])
    assert len(reasons) == len(set(reasons))


def test_f002_pilot_reference_run_is_a_technical_reference_only():
    """F-002 scenario P: explicit pilot universe in evaluation mode is allowed, keeps its
    pilot grade and is never reported as a valid performance evaluation."""
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    uni = PilotUniverse(series, version=f"pilot-{len(series)}")
    res = run_portfolio(series, cands, params(), universe=uni)
    ua = res.universe_audit
    assert ua["universe_version"] == "pilot-1" and ua["universe_grade"] == "pilot"
    assert ua["valid_for_evaluation"] is False and PILOT_NOT_PIT_REASON in ua["invalid_reasons"]
    assert RECONSTRUCTED_REASON not in ua["invalid_reasons"]
