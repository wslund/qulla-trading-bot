"""U2B-FREE-3C-2a: local price history as evidence about instrument intervals. Synthetic
series and inventories only; no network, no model change."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tradingbot.data.bar_evidence import (
    HISTORY_FLOOR_STATUS,
    LEFT_CENSORED,
    PROVIDER_FIRST_BAR,
    PROVIDER_FIRST_BAR_CLAIM,
    UNUSABLE,
    BarEvidenceError,
    EvidencePolicy,
    evidence_report,
    first_bar_evidence,
    inventory_local_series,
    run_inventory,
    series_facts,
    write_report,
)
from tradingbot.data.quality import trading_sessions
from tradingbot.data.schema import AS_TRADED, NORMALIZED_COLUMNS, SPLIT_ADJUSTED, FetchMeta
from tradingbot.data.store import ParquetStore
from tradingbot.data.universe_model import (
    DERIVED,
    EXACT,
    OBSERVED,
    Identifier,
    Instrument,
    Listing,
    TickerSpan,
    UniverseModel,
)

from .test_universe_timeline import F1, F2, inv, ob

SRC = "alpaca"
SYM = "SYNQ"  # synthetic symbol, no real instrument
IID = "FIGI-SYNQ0001"
PV = "alpaca v2 bars feed=sip adjustment=raw"
REQ_START, REQ_END = date(2024, 1, 2), date(2024, 12, 31)
D1 = date(2024, 6, 3)  # first Massive observation of the synthetic instrument
T0 = datetime(2026, 1, 10, 6, 0, tzinfo=UTC)
T1 = datetime(2026, 2, 10, 6, 0, tzinfo=UTC)


def sessions(lo: date, hi: date) -> list[date]:
    return [d.date() for d in trading_sessions("XNYS", lo, hi)]


def frame(dates: list[date], *, basis: str = AS_TRADED, zero_first: bool = False) -> pd.DataFrame:
    n = len(dates)
    df = pd.DataFrame(
        {
            "date": dates,
            "ticker": SYM,
            "open": 10.0,
            "high": 10.5,
            "low": 9.5,
            "close": 10.0,
            "volume": [1000.0] * n,
            "adj_close": np.nan,
            "adj_factor": np.nan,
            "split_ratio": np.nan,
            "dividend": np.nan,
            "source": SRC,
            "price_basis": basis,
        }
    )[NORMALIZED_COLUMNS]
    if zero_first:
        df.loc[0, "volume"] = 0.0
    return df


def write_series(
    root: Path,
    dates: list[date],
    *,
    requested=(REQ_START, REQ_END),
    fetched=(T0, T1),
    basis: str = AS_TRADED,
    quality: str = "OK",
    provider_version: str = PV,
    meta_override: dict | None = None,
    zero_first: bool = False,
) -> ParquetStore:
    store = ParquetStore(root)
    df = frame(dates, basis=basis, zero_first=zero_first)
    meta = FetchMeta(
        SRC,
        SYM,
        requested[0],
        requested[1],
        fetched[-1],
        provider_version,
        "raw",
        actual_start=dates[0],
        actual_end=dates[-1],
        rows=len(dates),
        fetch_rows=len(dates),
        fetch_history=[
            f"{requested[0]}..{requested[1]} fetched {t.isoformat()} rows={len(dates)} mode=upsert"
            for t in fetched
        ],
        quality_status=quality,
    )
    store.write_processed(meta, df)
    if meta_override:
        p = store.meta_path(SRC, SYM)
        m = json.loads(p.read_text())
        m.update(meta_override)
        p.write_text(json.dumps(m))
    return store


def model(
    *, confidence: str = EXACT, extra_owner: str | None = None, d1: date = D1
) -> UniverseModel:
    m = UniverseModel(version="massive-recon-synthetic")
    m.instruments.append(Instrument(IID, "Synthetic Q", "common_stock", "US", "observed", F1))
    m.listings.append(Listing(IID, "XNAS", d1, None, OBSERVED, "observed", F1))
    m.ticker_spans.append(TickerSpan(IID, SYM, d1, None, "observed", F1))
    m.identifiers.append(Identifier(IID, "share_class_figi", "SYNQ0001", None, None, confidence,
                                    "observed", F1))  # fmt: skip
    if extra_owner:
        m.instruments.append(Instrument(extra_owner, "Other", "common_stock", "US", "o", F1))
        m.listings.append(Listing(extra_owner, "XNAS", REQ_START, D1, OBSERVED, "o", F1))
        m.ticker_spans.append(TickerSpan(extra_owner, SYM, REQ_START, D1, "o", F1))
        m.identifiers.append(Identifier(extra_owner, "share_class_figi", "OTHER001", None, None,
                                        EXACT, "o", F1))  # fmt: skip
    return m


def grade(store: ParquetStore, m: UniverseModel | None, invs=(), **pol):
    facts = series_facts(store, SRC, SYM)
    return first_bar_evidence(
        store, facts, model=m, inventories=list(invs), policy=EvidencePolicy(**pol)
    )


FULL = sessions(REQ_START, REQ_END)


# --- inventory from metadata only ---------------------------------------------------------------


def test_inventory_reads_metadata_only_and_separates_fetch_time_from_bar_dates(tmp_path):
    store = write_series(tmp_path, FULL)
    facts = inventory_local_series(store, SRC)
    assert len(facts) == 1 and facts[0].symbol == SYM
    f = facts[0]
    assert f.actual_start == FULL[0] and f.actual_end == FULL[-1] and f.rows == len(FULL)
    assert f.fetched_at_first == T0 and f.fetched_at_last == T1 and f.fetch_count == 2
    assert f.fetched_at_first.year == 2026 and f.actual_start.year == 2024
    assert inventory_local_series(store, "nosuchsource") == []


# --- left censoring and tolerance boundaries ----------------------------------------------------


BOUNDARIES = [
    (0, 5, LEFT_CENSORED),
    (5, 5, LEFT_CENSORED),
    (6, 5, PROVIDER_FIRST_BAR),
    (6, 6, LEFT_CENSORED),
    (1, 0, PROVIDER_FIRST_BAR),
    (0, 0, LEFT_CENSORED),
]


@pytest.mark.parametrize("gap, tol, expected", BOUNDARIES)
def test_tolerance_boundaries_in_sessions(tmp_path, gap, tol, expected):
    dates = FULL[gap:]
    store = write_series(tmp_path, dates)
    e = grade(store, model(), tolerance_sessions=tol)
    assert e.gap_before_first_sessions == gap
    assert e.grade == expected and e.reasons == ()
    assert e.first_bar == dates[0] and e.requested_start == REQ_START


def test_series_starting_at_requested_start_is_left_censored_with_no_start_claim(tmp_path):
    store = write_series(tmp_path, FULL)
    e = grade(store, model())
    assert e.grade == LEFT_CENSORED and e.left_censored is True
    assert "ipo" not in e.claim.lower() and "no earlier" not in e.claim.lower()
    assert e.unowned_bars == len(sessions(REQ_START, D1 - timedelta(days=1)))
    assert "unowned_bars" in e.flags


def test_large_empty_interval_before_first_bar_is_provider_first_bar_not_an_ipo_claim(tmp_path):
    dates = sessions(date(2024, 9, 3), REQ_END)
    store = write_series(tmp_path, dates)
    e = grade(store, model())
    assert e.grade == PROVIDER_FIRST_BAR and e.claim == PROVIDER_FIRST_BAR_CLAIM
    assert "not a verified first trading day or IPO date" in e.claim
    assert "no earlier than" not in e.claim
    assert e.gap_before_first_sessions > 5 and e.left_censored is False
    assert e.instrument_id == IID and e.identity_confidence == EXACT
    assert e.identity_method == "date_resolved"


def test_bars_before_requested_start_are_flagged_and_censored(tmp_path):
    store = write_series(tmp_path, FULL, requested=(date(2024, 3, 1), REQ_END))
    e = grade(store, model())
    assert "bars_before_requested_start" in e.flags and e.gap_before_first_sessions == 0
    assert e.grade == LEFT_CENSORED


# --- history floor: unverified assumption, downgrade only ---------------------------------------


def test_history_floor_turns_large_gap_into_left_censored_and_never_promotes(tmp_path):
    floor = date(2024, 9, 3)
    dates = sessions(floor, REQ_END)
    store = write_series(tmp_path, dates)
    assert grade(store, model()).grade == PROVIDER_FIRST_BAR
    e = grade(store, model(), history_floor=floor)
    assert e.grade == LEFT_CENSORED and e.history_floor_hit is True
    assert e.history_floor == floor and HISTORY_FLOOR_STATUS == "unverified"
    assert e.history_floor_status == "unverified"
    # a floor well before the series changes nothing; bars before the floor expose the assumption
    assert grade(store, model(), history_floor=date(2016, 1, 4)).grade == PROVIDER_FIRST_BAR
    e2 = grade(store, model(), history_floor=date(2024, 10, 1))
    assert "bars_before_history_floor" in e2.flags and e2.history_floor_hit is False


def test_default_alpaca_floor_is_applied_and_reported(tmp_path):
    dates = sessions(date(2016, 1, 4), date(2016, 3, 31))
    store = write_series(tmp_path, dates, requested=(date(2015, 1, 2), date(2016, 3, 31)))
    e = grade(store, model(d1=date(2016, 2, 1)))
    assert e.history_floor == date(2016, 1, 4) and e.history_floor_hit is True
    assert e.grade == LEFT_CENSORED and e.gap_before_first_sessions > 5


# --- identity -----------------------------------------------------------------------------------


def test_no_model_means_unverified_identity_and_unusable(tmp_path):
    store = write_series(tmp_path, FULL)
    e = grade(store, None)
    assert e.grade == UNUSABLE and e.reasons == ("identity_unverified",)
    assert e.instrument_id is None and e.first_bar == FULL[0]  # facts kept, no claim


def test_non_exact_identity_is_unusable(tmp_path):
    store = write_series(tmp_path, FULL)
    e = grade(store, model(confidence=DERIVED))
    assert e.grade == UNUSABLE and "identity_not_exact" in e.reasons
    assert e.instrument_id == IID and e.identity_confidence is None


def test_symbol_owned_by_two_instruments_in_the_series_window_is_unusable(tmp_path):
    store = write_series(tmp_path, FULL)
    e = grade(store, model(extra_owner="FIGI-OTHER001"))
    assert e.grade == UNUSABLE and "identity_mixed_series" in e.reasons
    assert e.instrument_id is None


def test_symbol_unknown_to_model_is_unresolved(tmp_path):
    store = write_series(tmp_path, FULL)
    m = model()
    m.ticker_spans = [TickerSpan(IID, "ZZQQ", D1, None, "observed", F1)]
    e = grade(store, m)
    assert e.grade == UNUSABLE and "identity_unresolved" in e.reasons


# --- ticker reuse against raw Massive observations (inactive rows included) ---------------------


def test_inactive_observation_of_another_instrument_without_date_is_reuse_risk(tmp_path):
    dates = sessions(date(2024, 9, 3), REQ_END)
    store = write_series(tmp_path, dates)
    old = ob(D1, F1, SYM, "FIGI-OLD00001", active=False)  # no delisting date → unknown end
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID), old])]
    e = grade(store, model(), invs)
    assert e.grade == UNUSABLE and e.reuse_risk is True and "ticker_reuse_risk" in e.reasons


def test_old_owner_delisted_before_first_bar_is_cleared(tmp_path):
    dates = sessions(date(2024, 9, 3), REQ_END)
    store = write_series(tmp_path, dates)
    old = ob(D1, F1, SYM, "FIGI-OLD00001", active=False, delisted=date(2024, 8, 30))
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID), old])]
    e = grade(store, model(), invs)
    assert e.reuse_risk is False and e.grade == PROVIDER_FIRST_BAR


def test_old_owner_delisted_after_first_bar_or_uncertain_is_reuse_risk(tmp_path):
    dates = sessions(date(2024, 9, 3), REQ_END)
    store = write_series(tmp_path, dates)
    late = ob(D1, F1, SYM, "FIGI-OLD00001", active=False, delisted=date(2024, 9, 3))
    assert grade(store, model(), [inv(D1, F1, [late])]).reuse_risk is True
    unc = ob(D1, F1, SYM, "FIGI-OLD00002", active=False, delisted=date(2024, 1, 5),
             dl_unc="after_effective_date")  # fmt: skip
    assert grade(store, model(), [inv(D1, F1, [unc])]).reuse_risk is True
    active_other = ob(date(2025, 11, 20), F2, SYM, "FIGI-NEW00001")
    assert grade(store, model(), [inv(date(2025, 11, 20), F2, [active_other])]).reuse_risk is True


# --- quality, gaps, price basis, provider version -----------------------------------------------


def test_quality_fail_in_meta_or_on_bars_is_unusable(tmp_path):
    store = write_series(tmp_path, FULL, quality="FAIL")
    assert "quality_fail" in grade(store, model()).reasons
    bad = FULL + [date(2025, 1, 1)]  # holiday row → FAIL on the bars, meta still says OK
    store2 = write_series(tmp_path / "b", bad)
    e = grade(store2, model())
    assert e.quality_status == "FAIL" and e.quality_status_meta == "OK"
    assert "quality_fail" in e.reasons and "quality_status_changed" in e.flags


def test_gaps_are_reported_as_warn_but_not_read_as_delisting(tmp_path):
    dates = FULL[:60] + FULL[80:]
    store = write_series(tmp_path, dates, quality="WARN")
    e = grade(store, model())
    assert e.grade == LEFT_CENSORED and e.sessions_missing == 20
    assert "sessions_missing" in e.flags and "quality_warn" in e.flags
    assert e.reasons == () and e.last_bar == FULL[-1]
    assert not any("delist" in f for f in e.flags)


def test_zero_volume_first_bar_is_flagged(tmp_path):
    store = write_series(tmp_path, FULL, zero_first=True)
    e = grade(store, model())
    assert "first_bar_zero_volume" in e.flags and e.zero_volume_bars == 1


def test_wrong_or_unknown_price_basis_is_unusable(tmp_path):
    store = write_series(tmp_path, FULL, basis=SPLIT_ADJUSTED)
    e = grade(store, model())
    assert "price_basis_not_as_traded" in e.reasons and e.price_basis == SPLIT_ADJUSTED
    store2 = write_series(tmp_path / "b", FULL, basis="whatever")
    assert "unknown_price_basis" in grade(store2, model()).reasons
    df = store2.read_processed(SRC, SYM).drop(columns=["price_basis"])
    df.to_parquet(store2.processed_path(SRC, SYM), index=False)  # schema v1 file
    assert grade(store2, model()).reasons == ("unknown_price_basis",)


def test_mixed_series_and_provider_version_requirements(tmp_path):
    store = write_series(tmp_path, FULL)
    df = store.read_processed(SRC, SYM)
    df.loc[df.index[-10:], "price_basis"] = SPLIT_ADJUSTED
    df.to_parquet(store.processed_path(SRC, SYM), index=False)
    e = grade(store, model())
    assert "mixed_series" in e.reasons and e.price_basis is None
    store2 = write_series(tmp_path / "b", FULL, provider_version="alpaca v2 bars feed=iex")
    assert grade(store2, model()).reasons == ()  # not enforced by default
    e2 = grade(store2, model(), required_provider_version=PV)
    assert e2.reasons == ("provider_version_mismatch",)


def test_meta_that_contradicts_stored_bars_is_not_trusted(tmp_path):
    store = write_series(tmp_path, FULL, meta_override={"actual_start": "2023-01-03"})
    e = grade(store, model())
    assert "meta_mismatch" in e.reasons and e.first_bar == FULL[0]
    store2 = write_series(tmp_path / "b", FULL, meta_override={"rows": 3})
    assert "meta_mismatch" in grade(store2, model()).reasons


def test_too_few_bars_is_unusable(tmp_path):
    store = write_series(tmp_path, FULL[-10:])
    assert grade(store, model()).reasons == ("too_few_bars",)
    assert grade(store, model(), min_bars=10).reasons == ()


# --- fetch time vs trade dates ------------------------------------------------------------------


def test_fetched_at_is_knowledge_time_not_a_bar_date(tmp_path):
    store = write_series(tmp_path, FULL)
    e = grade(store, model())
    assert e.fetched_at_first == T0 and e.fetched_at_last == T1
    assert e.first_bar == FULL[0] and e.first_bar < e.fetched_at_first.date()
    d = e.to_dict()
    assert d["fetched_at_last"].startswith("2026-02-10T") and d["first_bar"] == "2024-01-02"
    store2 = write_series(tmp_path / "b", FULL, meta_override={"fetched_at": None})
    assert "fetched_at_missing" in grade(store2, model()).reasons


# --- aggregated report: no identifiers, deterministic, model untouched --------------------------


def test_report_is_aggregated_without_identifiers_and_refuses_them(tmp_path):
    store = write_series(tmp_path, sessions(date(2024, 9, 3), REQ_END))
    m = model()
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID, cik="77001")])]
    before = m.checksum()
    evs, rep = run_inventory(store, SRC, model=m, inventories=invs)
    assert m.checksum() == before  # read-only
    assert rep.series_total == 1 and rep.by_grade[PROVIDER_FIRST_BAR] == 1
    assert rep.point_in_time is False and rep.pit_verified is False and rep.model_changed is False
    assert rep.provider_first_bar_claim == PROVIDER_FIRST_BAR_CLAIM
    text = json.dumps(rep.to_dict())
    for secret in (SYM, IID, "SYNQ0001", "77001"):
        assert secret not in text
    out = write_report(rep, tmp_path / "research" / "r.json", forbidden={SYM, IID, "77001"})
    assert out.exists()
    rep.flags["SYNQ"] = 1  # a leaked key must be refused
    with pytest.raises(BarEvidenceError, match="refused"):
        write_report(rep, tmp_path / "research" / "r2.json", forbidden={SYM})


def test_report_counts_grades_reasons_and_causes(tmp_path):
    stores = [
        write_series(tmp_path / "a", FULL),
        write_series(tmp_path / "b", sessions(date(2024, 9, 3), REQ_END)),
        write_series(tmp_path / "c", FULL, quality="FAIL"),
    ]
    m = model()
    evs = [grade(s, m) for s in stores] + [grade(stores[0], None)]
    rep = evidence_report(evs, source=SRC, policy=EvidencePolicy(), universe_version=m.version)
    assert rep.by_grade == {LEFT_CENSORED: 1, PROVIDER_FIRST_BAR: 1, UNUSABLE: 2}
    assert rep.unusable_by_reason == {"identity_unverified": 1, "quality_fail": 1}
    assert rep.left_censored_by_cause == {"requested_start": 1}
    assert rep.identity_by_method == {"date_resolved": 3, "none": 1}
    assert rep.first_bar_min == "2024-01-02" and rep.first_bar_max == "2024-09-03"
    assert rep.fetched_at_min.startswith("2026-01-10") and rep.policy["tolerance_sessions"] == 5


def test_determinism(tmp_path):
    store = write_series(tmp_path, FULL[:120] + FULL[140:])
    m = model()
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID)])]
    r1 = run_inventory(store, SRC, model=m, inventories=invs)[1].to_dict()
    r2 = run_inventory(store, SRC, model=m, inventories=invs)[1].to_dict()
    assert r1 == r2


def test_cli_writes_aggregate_only(tmp_path, monkeypatch, capsys):
    from scripts.bar_evidence_report import main

    write_series(tmp_path / "data", sessions(date(2024, 9, 3), REQ_END))
    model().write(tmp_path / "data")
    inv(D1, F1, [ob(D1, F1, SYM, IID, cik="0001234567")]).write(tmp_path / "data")
    out = tmp_path / "data" / "research" / "r.json"
    rc = main([
        "--data-dir", str(tmp_path / "data"), "--universe", "massive-recon-synthetic",
        "--inventory", f"massive-{D1}-{F1.strftime('%Y%m%dT%H%M%SZ')}", "--out", str(out),
    ])  # fmt: skip
    assert rc == 0
    text = out.read_text() + capsys.readouterr().out
    assert SYM not in text and IID not in text and "SYNQ0001" not in text
    rep = json.loads(out.read_text())
    assert rep["by_grade"][PROVIDER_FIRST_BAR] == 1 and rep["model_changed"] is False
