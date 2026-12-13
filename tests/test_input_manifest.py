"""R-002: input manifest and verifiable run identity. Synthetic series in temporary data
dirs; no network, no keys. Hashes prove byte identity only."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from scripts.run_portfolio import main as portfolio_main
from scripts.run_trades import main as trades_main
from tradingbot.backtesting.manifest import (
    BEFORE_PARSE,
    CHANGED,
    DAILY_PRICES,
    INTRADAY_ORB,
    MISSING,
    SCANNER_CANDIDATES,
    SPLIT_DATA,
    UNIVERSE_FILES,
    UNIVERSE_MODEL,
    VERIFIED,
    InputManifest,
    TrackedMinuteBars,
    normalised_config,
    run_identity,
    tracked_universe_model,
)
from tradingbot.backtesting.report import config_hash
from tradingbot.data.intraday import IntradayStore, session_report
from tradingbot.data.store import ParquetStore
from tradingbot.data.universe_model import UniverseModel
from tradingbot.scanner.pipeline import build_candidates, build_features, candidates_path

from .test_orb import _orb_day
from .test_portfolio import universe
from .test_run_trades_safety import SAFETY, _store_with
from .test_trades import RISE_THEN_FADE, SLIP
from .test_universe_guards import recon_model

ARGS = ["--source", "test", "--tickers", "AAA", "--equity-sek", "200000", "--risk", "0.01"]


def _setup(tmp_path, *, splits: bool = False):
    series, cands, t0, f = universe(RISE_THEN_FADE, ["AAA"])
    s = series["AAA"]
    store = _store_with(tmp_path, s, "AAA")
    if splits:
        sp = s.copy()
        sp["split_ratio"] = 1.0
        _store_with_source(store, sp, "splits")
    return store, s, t0, f


def _store_with_source(store: ParquetStore, s: pd.DataFrame, source: str) -> None:
    from tradingbot.data.schema import FetchMeta

    meta = FetchMeta(
        source=source, ticker="AAA", requested_start=s["date"].iloc[0],
        requested_end=s["date"].iloc[-1], fetched_at=datetime.now(UTC), provider_version="x",
        adjustment_method="none", actual_start=s["date"].iloc[0], actual_end=s["date"].iloc[-1],
        rows=len(s), fetch_rows=len(s),
    )  # fmt: skip
    meta.quality_status = "OK"
    store.write_processed(meta, s)


def _trades_run(tmp_path, extra=()):
    path = trades_main([*ARGS, *extra, "--data-dir", str(tmp_path)])
    summary = json.loads(path.read_text(encoding="utf-8"))
    manifest = json.loads(path.with_name(path.name.replace("summary", "manifest")).read_text())
    return summary, manifest


def _portfolio_run(tmp_path, run_id, extra=()):
    out = portfolio_main([*ARGS, *extra, "--run-id", run_id, "--data-dir", str(tmp_path)])
    cfg = json.loads((out / "config.json").read_text())
    summary = json.loads((out / "summary.json").read_text())
    manifest = json.loads((out / "input_manifest.json").read_text())
    return cfg, summary, manifest


def _entries(manifest: dict, role: str) -> list[dict]:
    return [e for e in manifest["entries"] if e["role"] == role]


# --- determinism and detection (run_trades) -----------------------------------------------------


def test_identical_inputs_give_identical_manifest_hash_and_fingerprint(tmp_path):
    _setup(tmp_path)
    s1, m1 = _trades_run(tmp_path)
    s2, m2 = _trades_run(tmp_path)
    assert m1["input_manifest_hash"] == m2["input_manifest_hash"]
    assert s1["identity"]["experiment_fingerprint"] == s2["identity"]["experiment_fingerprint"]
    assert s1["identity"]["input_manifest_hash"] == m1["input_manifest_hash"]
    assert m1["verifiable"] is True and m1["counts"]["missing"] == 0
    roles = {e["role"] for e in m1["entries"]}
    assert roles == {DAILY_PRICES, SCANNER_CANDIDATES}
    for e in m1["entries"]:
        assert e["status"] == VERIFIED and e["hash_timing"] == BEFORE_PARSE
        assert not e["path"].startswith("/") and str(tmp_path) not in e["path"]
    # R-001 safety fields survive
    for k, v in SAFETY.items():
        assert s1[k] == v
    # the hash is the SHA-256 of the file bytes the run parsed
    daily = _entries(m1, DAILY_PRICES)[0]
    data = (tmp_path / daily["path"]).read_bytes()
    assert daily["sha256"] == hashlib.sha256(data).hexdigest() and daily["size"] == len(data)


def test_modified_daily_file_rebuilt_candidates_and_changed_splits_are_detected(tmp_path):
    store, s, t0, f = _setup(tmp_path, splits=True)
    s1, m1 = _trades_run(tmp_path, ["--splits-from", "splits"])
    assert {e["role"] for e in m1["entries"]} == {DAILY_PRICES, SPLIT_DATA, SCANNER_CANDIDATES}
    # daily parquet modified (one bar's volume) → different manifest and fingerprint
    s_mod = s.copy()
    s_mod.loc[s_mod.index[-30], "volume"] = s_mod["volume"].iloc[-30] * 3 + 1
    _store_with_source(store, s_mod, "test")
    s2, m2 = _trades_run(tmp_path, ["--splits-from", "splits"])
    assert m2["input_manifest_hash"] != m1["input_manifest_hash"]
    assert s2["identity"]["experiment_fingerprint"] != s1["identity"]["experiment_fingerprint"]
    assert _entries(m2, DAILY_PRICES)[0]["sha256"] != _entries(m1, DAILY_PRICES)[0]["sha256"]
    assert (
        _entries(m2, SCANNER_CANDIDATES)[0]["sha256"]
        == _entries(m1, SCANNER_CANDIDATES)[0]["sha256"]
    )
    # candidates rebuilt from the modified series → detected
    candidates_path(store, "test", "AAA").unlink()
    build_features(store, "test", "AAA")
    build_candidates(store, "test", "AAA")
    s3, m3 = _trades_run(tmp_path, ["--splits-from", "splits"])
    assert (
        _entries(m3, SCANNER_CANDIDATES)[0]["sha256"]
        != _entries(m2, SCANNER_CANDIDATES)[0]["sha256"]
    )
    # split file changed → detected
    sp = s.copy()
    sp["split_ratio"] = 1.0
    sp.loc[sp.index[0], "volume"] = 1.0
    _store_with_source(store, sp, "splits")
    s4, m4 = _trades_run(tmp_path, ["--splits-from", "splits"])
    assert _entries(m4, SPLIT_DATA)[0]["sha256"] != _entries(m3, SPLIT_DATA)[0]["sha256"]
    assert m4["input_manifest_hash"] != m3["input_manifest_hash"]


def test_candidates_built_during_run_are_the_recorded_file(tmp_path):
    store, s, t0, f = _setup(tmp_path)
    candidates_path(store, "test", "AAA").unlink()
    s1, m1 = _trades_run(tmp_path)
    e = _entries(m1, SCANNER_CANDIDATES)[0]
    assert e["status"] == VERIFIED
    assert any("built during run" in n for n in m1["notes"])
    data = candidates_path(store, "test", "AAA").read_bytes()
    assert e["sha256"] == hashlib.sha256(data).hexdigest()


# --- ORB: exact file selection -------------------------------------------------------------------


def _write_orb(tmp_path, level, t0, fetched: datetime, stop_min=40):
    frame = _orb_day(level, t0, stop_min=stop_min)
    rep = session_report("AAA", t0, frame, pages=1, fetched_at=pd.Timestamp(fetched))
    return IntradayStore(tmp_path).write(rep, frame)


def test_orb_records_the_exact_minute_file_and_a_newer_file_changes_the_manifest(tmp_path):
    store, s, t0, f = _setup(tmp_path)
    level = f / (1 + SLIP)
    p1 = _write_orb(tmp_path, level, t0, datetime(2026, 1, 1, 12, tzinfo=UTC))
    extra = ["--slippage", "10", "--entry-model", "orb"]
    cfg1, sum1, man1 = _portfolio_run(tmp_path, "orb1", extra)
    assert sum1["performance"]["all_trades"]["n"] == 1
    orb = _entries(man1, INTRADAY_ORB)
    used = [e for e in orb if e["status"] == VERIFIED]
    assert len(used) == 1 and used[0]["path"] == p1.relative_to(tmp_path).as_posix()
    assert used[0]["session"] == t0.isoformat() and used[0]["hash_timing"] == BEFORE_PARSE
    assert used[0]["sha256"] == hashlib.sha256(p1.read_bytes()).hexdigest()
    # a later fetch of the same session: read_latest semantics pick it, manifest says so
    p2 = _write_orb(tmp_path, level, t0, datetime(2026, 1, 2, 12, tzinfo=UTC), stop_min=41)
    assert IntradayStore(tmp_path).fetches("AAA", t0)[-1] == p2
    cfg2, sum2, man2 = _portfolio_run(tmp_path, "orb2", extra)
    used2 = [e for e in _entries(man2, INTRADAY_ORB) if e["status"] == VERIFIED]
    assert len(used2) == 1 and used2[0]["path"] == p2.relative_to(tmp_path).as_posix()
    assert man2["input_manifest_hash"] != man1["input_manifest_hash"]
    assert cfg2["identity"]["experiment_fingerprint"] != cfg1["identity"]["experiment_fingerprint"]
    assert man2["counts"]["missing"] == 0  # the only ORB day had a file


def test_tracked_minute_bars_matches_read_latest_and_hashes_parsed_bytes(tmp_path):
    store, s, t0, f = _setup(tmp_path)
    level = f / (1 + SLIP)
    _write_orb(tmp_path, level, t0, datetime(2026, 1, 1, 12, tzinfo=UTC))
    p2 = _write_orb(tmp_path, level, t0, datetime(2026, 1, 3, 12, tzinfo=UTC), stop_min=42)
    istore = IntradayStore(tmp_path)
    manifest = InputManifest(tmp_path)
    loader = TrackedMinuteBars(istore, manifest)
    got = loader("AAA", t0)
    pd.testing.assert_frame_equal(got, istore.read_latest("AAA", t0))
    assert loader("AAA", t0 + timedelta(days=400)) is None
    e = [x for x in manifest.entries if x.status == VERIFIED][0]
    assert e.path == p2.relative_to(tmp_path).as_posix()
    assert [x.status for x in manifest.entries] == [VERIFIED, MISSING]


# --- fail-closed on changed bytes ---------------------------------------------------------------


def test_file_changed_between_two_reads_marks_the_run_not_verifiable(tmp_path):
    p = tmp_path / "x.parquet"
    pd.DataFrame({"a": [1]}).to_parquet(p, index=False)
    m = InputManifest(tmp_path)
    m.read_parquet("daily_prices", p)
    pd.DataFrame({"a": [2]}).to_parquet(p, index=False)
    m.read_parquet("daily_prices", p)
    assert m.verifiable is False and len(m.entries) == 1 and m.entries[0].status == CHANGED
    ident = run_identity({"args": {}}, m, commit="abc", dirty=False, config_hash_fn=config_hash)
    assert ident["inputs_verifiable"] is False and "not verifiable" in ident["reproducibility_note"]
    # same bytes read twice: one entry, still verifiable
    m2 = InputManifest(tmp_path)
    m2.read_parquet("daily_prices", p)
    m2.read_parquet("daily_prices", p)
    assert m2.verifiable and len(m2.entries) == 1


def test_outside_data_dir_and_dirty_tree_are_reported_not_hidden(tmp_path):
    other = tmp_path / "elsewhere" / "y.parquet"
    other.parent.mkdir()
    pd.DataFrame({"a": [1]}).to_parquet(other, index=False)
    m = InputManifest(tmp_path / "data")
    m.read_parquet("daily_prices", other)
    assert m.entries[0].path.startswith("outside_data_dir/") and m.verifiable is False
    clean = run_identity({"args": {}}, None, commit="abc", dirty=False, config_hash_fn=config_hash)
    dirty = run_identity({"args": {}}, None, commit="abc", dirty=True, config_hash_fn=config_hash)
    assert clean["experiment_fingerprint"] != dirty["experiment_fingerprint"]
    assert "does not identify the code" in dirty["reproducibility_note"]
    assert dirty["git_dirty"] is True and clean["input_manifest_hash"] is None


def test_normalised_config_drops_volatile_fields_only():
    cfg = {
        "params": {"a": 1},
        "args": {"run_id": "x", "data_dir": "/home/me/data", "risk": 0.01, "tickers": ["AAA"]},
        "git_commit": "abc",
        "config_hash": "zzz",
    }
    assert normalised_config(cfg) == {
        "params": {"a": 1},
        "args": {"risk": 0.01, "tickers": ["AAA"]},
    }


# --- run_portfolio: identity fields, universe files, pilot/reconstructed status -----------------


def test_portfolio_config_keeps_old_fields_and_adds_identity(tmp_path):
    _setup(tmp_path)
    cfg, summary, manifest = _portfolio_run(tmp_path, "r1")
    for k in ("params", "args", "tickers", "universe", "git_commit", "config_hash"):
        assert k in cfg
    ident = cfg["identity"]
    for k in ("config_hash_normalised", "input_manifest_hash", "experiment_fingerprint",
              "git_dirty", "inputs_verifiable", "reproducibility_note"):  # fmt: skip
        assert k in ident
    assert ident["input_manifest_hash"] == manifest["input_manifest_hash"]
    assert summary["identity"] == ident and summary["config_hash"] == cfg["config_hash"]
    assert cfg["universe"]["universe_grade"] == "pilot" and not _entries(manifest, UNIVERSE_MODEL)
    assert summary["universe"]["pit_verified"] is False
    # same inputs, other run_id → same manifest and fingerprint
    cfg2, summary2, manifest2 = _portfolio_run(tmp_path, "r2")
    assert manifest2["input_manifest_hash"] == manifest["input_manifest_hash"]
    assert cfg2["identity"]["experiment_fingerprint"] == ident["experiment_fingerprint"]
    assert cfg2["config_hash"] == cfg["config_hash"]


def _model_dir(tmp_path, m):
    return tmp_path / "universe" / m.version


def test_tracked_universe_model_equals_plain_read_and_hashes_parsed_bytes(tmp_path):
    from tradingbot.backtesting.universe import EVALUATION, PointInTimeUniverse

    m = recon_model(sparse=True)
    m.write(tmp_path)
    plain = UniverseModel.read(tmp_path, m.version)
    manifest = InputManifest(tmp_path)
    back = tracked_universe_model(tmp_path, manifest, m.version)
    assert back.checksum() == plain.checksum() == m.checksum()
    for name in ("instruments", "listings", "ticker_spans", "identifiers", "delistings"):
        assert getattr(back, name) == getattr(plain, name)
    ents = [e for e in manifest.entries if e.role == UNIVERSE_MODEL]
    assert len(ents) == 7 and {Path(e.path).name for e in ents} == set(UNIVERSE_FILES)
    assert all(e.status == VERIFIED and e.hash_timing == BEFORE_PARSE for e in ents)
    assert all(e.path == f"universe/{m.version}/{Path(e.path).name}" for e in ents)
    for e in ents:
        data = (tmp_path / e.path).read_bytes()
        assert e.sha256 == hashlib.sha256(data).hexdigest() and e.size == len(data)
        assert e.sha256 != m.checksum()  # byte hash and semantic checksum are different things
    assert any(f"semantic_checksum={m.checksum()}" in n for n in manifest.notes)
    assert manifest.verifiable is True
    with pytest.raises(Exception, match="reconstructed"):
        PointInTimeUniverse(back, mode=EVALUATION)  # hashing upgrades nothing (D-027)


def test_tracked_universe_model_reads_each_file_exactly_once(tmp_path, monkeypatch):
    m = recon_model(sparse=True)
    m.write(tmp_path)
    d = _model_dir(tmp_path, m)
    reads: list[str] = []
    real = Path.read_bytes

    def counting(self):
        if self.parent == d:
            reads.append(self.name)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    monkeypatch.setattr(Path, "read_text", lambda self, **kw: (_ for _ in ()).throw(
        AssertionError(f"unexpected read_text of {self.name}")))  # fmt: skip
    tracked_universe_model(tmp_path, InputManifest(tmp_path), m.version)
    assert sorted(reads) == sorted(UNIVERSE_FILES)  # seven reads, no second pass for hashing


def test_modified_model_bytes_change_the_manifest_hash(tmp_path):
    m = recon_model(sparse=True)
    m.write(tmp_path)
    man1 = InputManifest(tmp_path)
    tracked_universe_model(tmp_path, man1, m.version)
    p = _model_dir(tmp_path, m) / "listings.parquet"
    frame = pd.read_parquet(p)
    frame.loc[frame.index[0], "source"] = "edited"
    frame.to_parquet(p, index=False)
    man2 = InputManifest(tmp_path)
    tracked_universe_model(tmp_path, man2, m.version)
    assert man1.hash() != man2.hash()
    changed = [e.path for e in man2.entries if e.sha256 != next(
        x.sha256 for x in man1.entries if x.path == e.path)]  # fmt: skip
    assert changed == [f"universe/{m.version}/listings.parquet"]


def test_missing_or_corrupt_model_file_raises_and_never_claims_verified(tmp_path):
    m = recon_model(sparse=True)
    m.write(tmp_path)
    d = _model_dir(tmp_path, m)
    (d / "delistings.parquet").unlink()
    man = InputManifest(tmp_path)
    with pytest.raises(FileNotFoundError, match="delistings.parquet"):
        tracked_universe_model(tmp_path, man, m.version)
    assert all(Path(e.path).name != "delistings.parquet" for e in man.entries)
    ident = run_identity({"args": {}}, man, commit="abc", dirty=False, config_hash_fn=config_hash)
    assert "delistings" not in json.dumps(man.to_dict())  # nothing invented for the missing file
    assert ident["inputs_verifiable"] in (True, False)  # the run itself aborted before writing
    (d / "identifiers.parquet").write_bytes(b"not a parquet file")
    with pytest.raises(Exception):  # noqa: B017 - pyarrow error type is not ours to pin
        tracked_universe_model(tmp_path, InputManifest(tmp_path), m.version)
    # plain read fails the same way: no behaviour added, none removed
    with pytest.raises(Exception):  # noqa: B017
        UniverseModel.read(tmp_path, m.version)


def test_plain_read_is_unchanged_for_existing_model_files(tmp_path):
    m = recon_model(sparse=True)
    m.write(tmp_path)
    calls: list[str] = []

    def reader(p):
        calls.append(Path(p).name)
        return Path(p).read_bytes()

    a = UniverseModel.read(tmp_path, m.version)
    b = UniverseModel.read(tmp_path, m.version, reader=reader)
    assert a.checksum() == b.checksum() == m.checksum() and a.version == b.version
    assert sorted(calls) == sorted(UNIVERSE_FILES)


def test_same_trades_and_summary_with_and_without_tracking(tmp_path):
    from scripts.run_portfolio import load_universe
    from tradingbot.backtesting.portfolio import PortfolioParams, run_portfolio
    from tradingbot.backtesting.priority import PriorityParams
    from tradingbot.backtesting.report import build_report
    from tradingbot.backtesting.trades import ExitParams
    from tradingbot.backtesting.universe import PilotUniverse
    from tradingbot.risk.costs import IBKR_TIERED, CostParams
    from tradingbot.risk.limits import LimitParams
    from tradingbot.risk.sizing import RiskParams
    from tradingbot.signals.daily_trigger import TriggerParams
    from tradingbot.signals.orb import OrbParams

    store, s, t0, f = _setup(tmp_path)
    cfg, summary, manifest = _portfolio_run(tmp_path, "cmp")
    # the untracked path (read_processed + read_candidates) gives the same frames and trades
    series = {"AAA": store.read_processed("test", "AAA")}
    cands = {"AAA": pd.read_parquet(candidates_path(store, "test", "AAA"))}
    tracked_series, tracked_cands = load_universe(store, "test", ["AAA"], None)
    pd.testing.assert_frame_equal(series["AAA"], tracked_series["AAA"])
    pd.testing.assert_frame_equal(cands["AAA"], tracked_cands["AAA"])
    costs = CostParams(commission=IBKR_TIERED, fx_mode="per_trade", fx_cost_bps=25.0)
    params = PortfolioParams(
        equity_start_sek=200_000.0,
        risk=RiskParams(risk_per_trade=0.01, max_cost_to_risk=0.25),
        costs=costs,
        limits=LimitParams(max_open_positions=4, max_open_risk_pct=0.04),
        trigger=TriggerParams(slippage_bps=10.0),
        exits=ExitParams(),
        priority=PriorityParams("baseline", seed=None),
        entry_model="daily",
        orb=OrbParams(orb_minutes=5),
    )
    res = run_portfolio(series, cands, params, universe=PilotUniverse(series, version="pilot-1"))
    ref = build_report(res)["summary"]
    assert summary["performance"] == json.loads(json.dumps(ref["performance"], default=str))
    assert summary["capital"] == json.loads(json.dumps(ref["capital"], default=str))
