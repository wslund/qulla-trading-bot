"""U2B-FREE-3C-1: local U0 ↔ Massive coverage comparison on synthetic snapshots. The report
must contain counts only – never a symbol – and must never claim identity or PIT."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tradingbot.data.snapshots import SnapshotStore, snapshot_alpaca_assets, snapshot_nasdaq
from tradingbot.data.universe_compare import (
    CompareError,
    compare_pair,
    coverage_report,
    load_alpaca_observation,
    load_massive_observation,
    load_nasdaq_observation,
)
from tradingbot.data.universe_massive import SnapshotImportError

from .test_snapshots import ASSETS, FakeHttp, nasdaq_http
from .test_snapshots_massive import A2, HDR, I2, KEY, page, row
from .test_universe_massive import A1D, D0, I1D, T0

T_U0 = datetime(2026, 11, 1, 19, 52, 22, tzinfo=UTC)
ALPACA_URL = "https://paper-api.alpaca.markets/v2/assets?asset_class=us_equity"
# fixture symbols (never allowed to appear in the report): AAPL MSFT ZZZZ A BRK.B SPY SIVB …
FIXTURE_SYMBOLS = {"AAPL", "MSFT", "ZZZZ", "A", "BRK.B", "SPY", "SIVB", "BRK=B", "NEWCO", "OLDCO"}

MASSIVE_ACTIVE = [
    row("AAPL", share_class_figi="BBG0SC000AAPL"),  # in all three
    row("A", primary_exchange="XNYS", share_class_figi="BBG0SC00000A"),  # nasdaq other + massive
    row("BRK.B", primary_exchange="XNYS", share_class_figi="BBG0SC00BRKB"),  # dot convention
    row("SPY", primary_exchange="ARCX", type="ETF"),  # ETF: excluded from strict, in all-active
    row("NEWCO", share_class_figi=None, composite_figi=None, cik=None),  # only massive, no id
]
MASSIVE_INACTIVE = [
    row(
        "MSFT", active=False, delisted_utc="2026-11-10T00:00:00Z"
    ),  # in U0 (Nov 1), inactive in Massive (Nov 20)
    row("OLDCO", active=False, delisted_utc=None),
]


def make_all(tmp_path):
    store = SnapshotStore(tmp_path)
    nd = snapshot_nasdaq(store, http_get=nasdaq_http(), now=T_U0)
    ad = snapshot_alpaca_assets(
        store,
        http_get=FakeHttp({ALPACA_URL: (200, {}, ASSETS)}),
        now=T_U0,
        api_key="k",
        secret_key="s",
    )
    http = FakeHttp(
        {
            A1D: (200, HDR, page(MASSIVE_ACTIVE[:3], next_url=A2)),
            A2: (200, HDR, page(MASSIVE_ACTIVE[3:])),
            I1D: (200, HDR, page(MASSIVE_INACTIVE, next_url=I2)),
            I2: (200, HDR, page([])),
        }
    )
    md = __import__("tradingbot.data.snapshots", fromlist=["x"]).snapshot_massive_tickers(
        store,
        effective_date=D0,
        http_get=http,
        now=T0,
        api_key=KEY,
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    return store, nd, ad, md


def _no_symbols(obj) -> bool:
    text = json.dumps(obj)
    return not any(f'"{s}"' in text for s in FIXTURE_SYMBOLS)


def test_sources_are_verified_and_reduced_to_counts_and_times(tmp_path):
    store, nd, ad, md = make_all(tmp_path)
    n = load_nasdaq_observation(nd)
    assert n.kind == "observation" and n.fetched_at == T_U0.isoformat()
    assert n.provider_time == "2026-11-01T20:02" and n.effective_date is None  # no timezone claimed
    assert n.rows_total == 6 and n.excluded_by_reason == {"etf": 1, "test_issue": 1}
    assert len(n.symbols) == 4 and n.by_exchange == {"XNAS": 2, "XNYS": 2}
    a = load_alpaca_observation(ad)
    assert a.kind == "observation" and a.provider_time is None and a.effective_date is None
    assert (
        a.rows_total == 2 and a.excluded_by_reason == {"status_inactive": 1} and len(a.symbols) == 1
    )
    assert "not a verified validity time" in a.note
    m_all, m_cs, snap = load_massive_observation(md)
    assert m_all.kind == "reconstruction" and m_all.effective_date == "2026-11-20"
    assert m_all.fetched_at == T0.isoformat() and len(m_all.symbols) == 5 and len(m_cs.symbols) == 4
    assert m_cs.excluded_by_reason == {"type_ETF": 1} and m_cs.by_exchange == {"XNAS": 2, "XNYS": 2}


def test_pairs_report_overlap_on_different_dates_without_identity_claims(tmp_path):
    store, nd, ad, md = make_all(tmp_path)
    n, a = load_nasdaq_observation(nd), load_alpaca_observation(ad)
    m = load_massive_observation(md)
    rep = coverage_report(n, a, m)
    d = rep.to_dict()
    assert _no_symbols(d), "the report must not contain any symbol"
    assert d["pit_verified"] is False and "no cross-source identity" in d["note"]
    by = {(p["a"], p["b"]): p for p in d["pairs"]}
    p = by[("nasdaq_trader", "massive_active_cs")]
    assert p["observation_dates_differ"] is True and p["days_between"] == 19
    assert p["a_time"].startswith("fetched_at=2026-11-01") and p["b_time"].startswith(
        "effective_date=2026-11-20"
    )
    assert (p["a_symbols"], p["b_symbols"], p["overlap"], p["only_in_a"], p["only_in_b"]) == (
        4,
        4,
        3,
        1,
        1,
    )
    assert p["identity_verified_cross_source"] == 0 and p["basis"] == "symbol_overlap_unverified"
    assert p["only_in_b_convention_suspects"] == 0 and p["only_in_a_convention_suspects"] == 0
    q = by[("nasdaq_trader", "massive_active_all")]
    assert (
        q["overlap"] == 3 and q["only_in_b"] == 2
    )  # SPY is only in Nasdaq's ETF bucket, NEWCO + SPY in all-active
    na = by[("nasdaq_trader", "alpaca_assets_paper")]
    assert (
        na["observation_dates_differ"] is False and na["days_between"] == 0 and na["overlap"] == 1
    )
    am = by[("alpaca_assets_paper", "massive_active_cs")]
    assert (am["a_symbols"], am["overlap"], am["only_in_a"], am["only_in_b"]) == (1, 1, 0, 3)
    assert d["massive_identity"] == {
        "strict_rows": 4,
        "with_share_class_figi": 3,
        "with_composite_figi_only": 0,
        "without_any_figi": 1,
        "without_cik": 1,
    }
    assert d["massive_inactive"]["rows"] == 2 and d["massive_inactive"]["with_delisted_utc"] == 1
    assert d["massive_inactive"]["nasdaq_trader_only_symbols_present_as_massive_inactive"] == 1
    assert (
        d["sources"]["nasdaq_trader"]["symbols"] == 4
        and "symbols" in d["sources"]["massive_active_cs"]
    )
    assert "none of that is decided here" in p["note"]


def test_convention_suspects_are_counted_not_normalised():
    from tradingbot.data.universe_compare import SourceObservation

    def obs(name, syms):
        return SourceObservation(
            name,
            "x",
            "2026-11-01T00:00:00+00:00",
            None,
            None,
            "observation",
            len(syms),
            frozenset(syms),
            {},
            {},
            "",
            "",
        )

    p = compare_pair(obs("x", {"BRK.B", "AAA"}), obs("y", {"BRK=B", "AAA"}))
    assert p.overlap == 1 and p.only_in_a == 1 and p.only_in_b == 1
    assert p.only_in_a_convention_suspects == 1 and p.only_in_b_convention_suspects == 1


def test_tampered_or_incomplete_u0_snapshots_are_refused(tmp_path):
    store, nd, ad, md = make_all(tmp_path)
    p = nd / "otherlisted.txt"
    p.write_bytes(p.read_bytes().replace(b"SPY", b"SPX"))
    with pytest.raises(CompareError, match="sha256 mismatch"):
        load_nasdaq_observation(nd)
    mp = ad / "manifest.json"
    man = json.loads(mp.read_text())
    man["status"] = "incomplete"
    mp.write_text(json.dumps(man))
    with pytest.raises(CompareError, match="only complete"):
        load_alpaca_observation(ad)
    with pytest.raises(CompareError, match="not an alpaca_assets"):
        load_alpaca_observation(nd)
    with pytest.raises(CompareError, match="is not nasdaq_trader"):
        load_nasdaq_observation(md)
    (md / "active_p0002.json").write_bytes(b"{}")
    with pytest.raises(SnapshotImportError):
        load_massive_observation(md)


def test_cli_writes_aggregated_json_without_symbols(tmp_path, capsys):
    store, nd, ad, md = make_all(tmp_path)
    spec = importlib.util.spec_from_file_location(
        "cmp_cli", Path(__file__).resolve().parents[1] / "scripts" / "compare_universe_sources.py"
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    out = tmp_path / "research" / "cmp.json"
    assert cli.main(["--data-dir", str(tmp_path), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert '"pit_verified": false' in printed and not any(
        f'"{s}"' in printed for s in FIXTURE_SYMBOLS
    )
    assert KEY not in printed
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert {p["a"] for p in rep["pairs"]} == {"nasdaq_trader", "alpaca_assets_paper"}
    assert cli.main(["--data-dir", str(tmp_path / "empty")]) == 1
    assert "no complete U0" in capsys.readouterr().err
    # a run without any Massive snapshot still compares the two U0 sources
    store2, nd2, ad2, _ = make_all(tmp_path / "b")
    import shutil

    shutil.rmtree(tmp_path / "b" / "snapshots" / "massive_tickers")
    assert cli.main(["--data-dir", str(tmp_path / "b"), "--out", str(tmp_path / "b.json")]) == 0
    rep2 = json.loads((tmp_path / "b.json").read_text())
    assert len(rep2["pairs"]) == 1 and rep2["massive_identity"] == {}
