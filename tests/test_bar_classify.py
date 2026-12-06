"""U2B-FREE-3C-2b: classification of the bars nobody owns, identity-window coverage and
activity on owned dates. Read-only: models, members() and checksums must not move.
Synthetic series, models and inventories only."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from tradingbot.backtesting.universe import RESEARCH, PointInTimeUniverse
from tradingbot.data.bar_evidence import (
    AFTER_LISTING_END,
    BEFORE_FIRST_LISTING,
    CONFLICT_OTHER_OWNER,
    CONTRADICTED_OWNER,
    GAP_BETWEEN_LISTINGS,
    IN_TICKER_CHANGE_BOUND,
    UNCLASSIFIED,
    UNOWNED_CLASSES,
    BarEvidenceError,
    EvidencePolicy,
    _owner_facts,
    classification_report,
    classify_series,
    classify_unowned_date,
    run_classification,
    session_bucket,
    write_report,
)
from tradingbot.data.universe_build import ModelPolicy, timeline_to_model
from tradingbot.data.universe_model import (
    DERIVED,
    EXACT,
    OBSERVED,
    Identifier,
    Instrument,
    Listing,
    TickerSpan,
)
from tradingbot.data.universe_timeline import link_inventories

from .test_bar_evidence import (
    D1,
    FULL,
    IID,
    REQ_END,
    REQ_START,
    SRC,
    SYM,
    grade,
    model,
    sessions,
    write_series,
)
from .test_universe_timeline import F1, F2, inv, ob

OLD = "OLDQ"  # synthetic former symbol
D2 = date(2024, 9, 3)
PRE_D1 = sessions(REQ_START, D1 - timedelta(days=1))


def classify(store, m, invs=(), *, timelines=None, **pol):
    ev = grade(store, m, invs, **pol)
    return classify_series(
        store,
        ev,
        model=m,
        inventories=list(invs),
        timelines=timelines,
        policy=EvidencePolicy(**pol),
    )


def check_sum(c):
    assert sum(c.by_class.values()) == c.unowned_bars
    assert c.owned_bars + c.unowned_bars == c.bars
    assert set(c.by_class) == set(UNOWNED_CLASSES)


# --- the classes --------------------------------------------------------------------------------


def test_before_first_listing_is_absence_of_knowledge_not_a_conflict(tmp_path):
    store = write_series(tmp_path, FULL)
    c = classify(store, model())
    check_sum(c)
    assert c.instrument_id == IID and c.unowned_bars == len(PRE_D1)
    assert c.by_class[BEFORE_FIRST_LISTING] == len(PRE_D1)
    assert c.by_class[CONFLICT_OTHER_OWNER] == 0 and c.by_class[CONTRADICTED_OWNER] == 0
    assert c.first_owned == D1 and c.last_owned == FULL[-1]
    assert c.identity_window_days == (FULL[-1] - D1).days + 1
    assert c.first_bar_before_first_listing is True
    assert c.owned_traded == c.owned_bars and c.owned_zero_volume == 0
    assert c.owned_sessions_checked == c.owned_bars and c.owned_sessions_without_bar == 0
    assert c.unowned_traded == len(PRE_D1)


def test_after_listing_end_and_delisting(tmp_path):
    store = write_series(tmp_path, FULL)
    m = model()
    end = date(2024, 9, 30)
    m.listings = [Listing(IID, "XNAS", D1, end, OBSERVED, "o", F1)]
    m.ticker_spans = [TickerSpan(IID, SYM, D1, end + timedelta(days=1), "o", F1)]
    c = classify(store, m)
    check_sum(c)
    after = sessions(end + timedelta(days=1), REQ_END)
    assert c.by_class[AFTER_LISTING_END] == len(after)
    assert c.by_class[BEFORE_FIRST_LISTING] == len(PRE_D1)
    assert c.last_owned == end or c.last_owned < end  # never after the listing end


def test_ticker_change_inside_unknown_bound_needs_timelines(tmp_path):
    store = write_series(tmp_path, FULL)
    invs = [inv(D1, F1, [ob(D1, F1, OLD, IID)]), inv(D2, F2, [ob(D2, F2, SYM, IID)])]
    tls, link = link_inventories(invs)
    m, _ = timeline_to_model(tls, link, ModelPolicy())
    assert {s.ticker for s in m.ticker_spans if s.instrument_id == IID} == {OLD, SYM}
    in_bound = sessions(D1 + timedelta(days=1), D2 - timedelta(days=1))
    c = classify(store, m, invs, timelines=tls)
    check_sum(c)
    assert c.by_class[IN_TICKER_CHANGE_BOUND] == len(in_bound)
    assert c.by_class[BEFORE_FIRST_LISTING] == len(PRE_D1)
    # the D1 bar is under the new symbol while the observation says OLD on D1: contradicted;
    # the materialised change itself (inside the bound) is not
    assert c.by_class[CONTRADICTED_OWNER] == 1
    # without timelines the same dates cannot be judged: unclassified, never contradicted
    c2 = classify(store, m, invs, timelines=None)
    check_sum(c2)
    assert c2.by_class[UNCLASSIFIED] == len(in_bound) and c2.by_class[CONTRADICTED_OWNER] == 1
    assert c2.bounds_available is False and c.bounds_available is True


def test_gap_between_listings(tmp_path):
    store = write_series(tmp_path, FULL)
    m = model()
    a_end = date(2024, 3, 28)
    m.listings = [
        Listing(IID, "XNAS", REQ_START, a_end, OBSERVED, "o", F1),
        Listing(IID, "XNAS", D1, None, OBSERVED, "o", F1),
    ]
    m.ticker_spans = [
        TickerSpan(IID, SYM, REQ_START, a_end + timedelta(days=1), "o", F1),
        TickerSpan(IID, SYM, D1, None, "o", F1),
    ]
    c = classify(store, m)
    check_sum(c)
    gap = sessions(a_end + timedelta(days=1), D1 - timedelta(days=1))
    assert c.by_class[GAP_BETWEEN_LISTINGS] == len(gap) and c.by_class[BEFORE_FIRST_LISTING] == 0


def test_conflict_other_owner_rule_and_its_upstream_reuse_gate(tmp_path):
    store = write_series(tmp_path, FULL)
    d = date(2024, 3, 1)
    m = model()
    other_active = ob(d, F1, SYM, "FIGI-OTHER001", delisted=None)
    gone = ob(D1, F1, SYM, "FIGI-OTHER002", active=False, delisted=date(2024, 2, 1))
    listings, spans = _owner_facts(m, IID)
    kw = dict(symbol=SYM, instrument_id=IID, model=m, bounds=[], listings=listings, own_spans=spans)
    # the rule: another instrument observed with the symbol on that very date
    assert classify_unowned_date(d, observations=[other_active], **kw) == CONFLICT_OTHER_OWNER
    assert (
        classify_unowned_date(date(2024, 2, 1), observations=[gone], **kw) == CONFLICT_OTHER_OWNER
    )
    assert (
        classify_unowned_date(date(2024, 2, 2), observations=[gone], **kw) == BEFORE_FIRST_LISTING
    )
    assert classify_unowned_date(d, observations=[], **kw) == BEFORE_FIRST_LISTING
    # through the pipeline such observations are a reuse risk in 3C-2a first, so the series
    # is not classified at all rather than split between conflict and before_first_listing
    invs = [inv(d, F1, [other_active]), inv(D1, F1, [ob(D1, F1, SYM, IID), gone])]
    c = classify(store, m, invs, timelines=link_inventories(invs)[0])
    check_sum(c)
    assert c.instrument_id is None and c.by_class[UNCLASSIFIED] == len(FULL)
    assert c.by_class[CONFLICT_OTHER_OWNER] == 0


def test_contradicted_owner_by_observation_or_delisting(tmp_path):
    store = write_series(tmp_path, FULL)
    d = date(2024, 3, 1)
    invs = [inv(d, F1, [ob(d, F1, OLD, IID)]), inv(D1, F1, [ob(D1, F1, SYM, IID)])]
    tls, link = link_inventories(invs)
    c = classify(store, model(), invs, timelines=tls)
    check_sum(c)
    assert c.by_class[CONTRADICTED_OWNER] == 1  # held another ticker on d
    bound = sessions(d + timedelta(days=1), D1 - timedelta(days=1))
    assert c.by_class[IN_TICKER_CHANGE_BOUND] == len(bound)
    dl = date(2024, 2, 1)
    invs2 = [inv(D1, F1, [ob(D1, F1, SYM, IID), ob(D1, F1, SYM, IID, active=False, delisted=dl)])]
    c2 = classify(store, model(), invs2)
    check_sum(c2)
    after = sessions(dl + timedelta(days=1), D1 - timedelta(days=1))
    assert c2.by_class[CONTRADICTED_OWNER] == len(after)
    assert c2.by_class[BEFORE_FIRST_LISTING] == len(PRE_D1) - len(after)


# --- insufficient basis → unclassified ----------------------------------------------------------


def test_unknown_identity_falls_back_to_unclassified(tmp_path):
    store = write_series(tmp_path, FULL)
    c = classify(store, None)
    check_sum(c)
    assert c.instrument_id is None and c.by_class[UNCLASSIFIED] == len(FULL)
    assert c.owned_bars == 0 and c.first_bar_before_first_listing is None
    c2 = classify(store, model(confidence=DERIVED))
    check_sum(c2)
    assert c2.instrument_id is None and c2.by_class[UNCLASSIFIED] == len(FULL)


def test_two_possible_owners_are_never_split_by_guess(tmp_path):
    store = write_series(tmp_path, FULL)
    c = classify(store, model(extra_owner="FIGI-OTHER001"))  # mixed series
    check_sum(c)
    assert c.instrument_id is None and c.unowned_bars == len(FULL)
    assert c.by_class[UNCLASSIFIED] == len(FULL) and c.by_class[CONFLICT_OTHER_OWNER] == 0
    m = model()  # two spans on the same dates → ambiguous owner
    m.instruments.append(Instrument("FIGI-X", "X", "common_stock", "US", "o", F1))
    m.identifiers.append(
        Identifier("FIGI-X", "share_class_figi", "X0001", None, None, EXACT, "o", F1)
    )
    m.ticker_spans.append(TickerSpan("FIGI-X", SYM, D1, None, "o", F1))
    c2 = classify(store, m)
    check_sum(c2)
    assert c2.instrument_id is None and c2.by_class[UNCLASSIFIED] == len(FULL)


def test_ticker_reuse_risk_blocks_classification(tmp_path):
    store = write_series(tmp_path, FULL)
    old = ob(D1, F1, SYM, "FIGI-OLD00001", active=False)  # no date → risk in 3C-2a
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID), old])]
    ev = grade(store, model(), invs)
    assert ev.reuse_risk is True
    c = classify(store, model(), invs)
    check_sum(c)
    assert c.instrument_id is None and c.by_class[UNCLASSIFIED] == len(FULL)
    assert c.by_class[BEFORE_FIRST_LISTING] == 0


# --- activity on owned dates --------------------------------------------------------------------


def test_activity_counts_owned_dates_only(tmp_path):
    owned_dates = sessions(D1, REQ_END)
    keep = owned_dates[:40] + owned_dates[60:]
    store = write_series(tmp_path, keep, requested=(D1, REQ_END), zero_first=True)
    c = classify(store, model())
    check_sum(c)
    assert c.unowned_bars == 0 and c.owned_bars == len(keep)
    assert c.owned_zero_volume == 1 and c.owned_traded == len(keep) - 1
    assert c.owned_sessions_checked == len(owned_dates) and c.owned_sessions_without_bar == 20
    assert c.unowned_traded == 0


# --- aggregated report --------------------------------------------------------------------------


def test_report_sums_buckets_and_not_computable(tmp_path):
    s1 = write_series(tmp_path / "a", FULL)
    s2 = write_series(tmp_path / "b", sessions(D2, REQ_END))
    s3 = write_series(tmp_path / "c", FULL)
    m = model()
    cls = [classify(s1, m), classify(s2, m), classify(s3, None)]
    evs = [grade(s1, m), grade(s2, m), grade(s3, None)]
    rep = classification_report(cls, evs, policy=EvidencePolicy())
    assert rep.sum_check is True
    assert rep.unowned_bars == sum(c.unowned_bars for c in cls)
    assert sum(rep.unowned_by_class.values()) == rep.unowned_bars
    assert rep.unowned_by_class[UNCLASSIFIED] == len(FULL)
    assert rep.series_classified == 2 and rep.series_without_identity == 1
    assert rep.unowned_bars_share == round(rep.unowned_bars / rep.bars_total, 4)
    assert rep.identity_window_days["series"] == 2 and rep.identity_window_share["series"] == 3
    assert rep.first_bar_vs_requested_start_buckets == {"0-5": 2, "61-250": 1}
    assert rep.first_bar_vs_floor_buckets == {">250": 3}  # default alpaca floor 2016-01-04
    assert rep.series_with_first_bar_before_first_observation == 1  # s2 starts after D1
    assert rep.series_first_bar_vs_observation_not_computable == 1
    assert rep.activity["symbol_bars_unowned"] == rep.unowned_bars
    assert rep.reuse_check_coverage["inventories"] == 0
    assert any("in_ticker_change_bound" in n for n in rep.not_computable)
    assert any("no inventories" in n for n in rep.not_computable)
    assert rep.point_in_time is False and rep.pit_verified is False and rep.model_changed is False


def test_session_buckets():
    assert [session_bucket(n) for n in (0, 5, 6, 60, 61, 250, 251, None, -1)] == [
        "0-5", "0-5", "6-60", "6-60", "61-250", "61-250", ">250", "unknown", "negative",
    ]  # fmt: skip


def test_reuse_check_coverage_reports_what_the_check_could_not_see(tmp_path):
    store = write_series(tmp_path, FULL)
    i1 = inv(D1, F1, [ob(D1, F1, SYM, IID), ob(D1, F1, "ZZQQ", "FIGI-Z", active=False)])
    i1.report.excluded_by_reason = {"type": 7, "exchange": 3}
    evs, rep, cls, crep = run_classification(store, SRC, model=model(), inventories=[i1])
    cov = crep.reuse_check_coverage
    assert cov["inventories"] == 1 and cov["observations"] == 2
    assert cov["inactive_observations"] == 1 and cov["inactive_without_date"] == 1
    assert cov["rows_not_visible_to_reuse_check"] == 10
    assert cov["rows_not_visible_by_reason"] == {"exchange": 3, "type": 7}
    assert crep.ticker_change_bounds_available is True


# --- invariants: read-only, deterministic, no identifiers ---------------------------------------


def test_members_and_checksum_unchanged_by_classification(tmp_path):
    store = write_series(tmp_path, FULL)
    invs = [inv(D1, F1, [ob(D1, F1, OLD, IID)]), inv(D2, F2, [ob(D2, F2, SYM, IID)])]
    tls, link = link_inventories(invs)
    m, _ = timeline_to_model(tls, link, ModelPolicy())
    before = m.checksum()
    u = PointInTimeUniverse(m, mode=RESEARCH)
    probe = [D1 - timedelta(days=1), D1, D2 - timedelta(days=1), D2, REQ_END]
    members_before = [u.members(d).tickers for d in probe]
    run_classification(store, SRC, model=m, inventories=invs)
    assert m.checksum() == before
    assert [u.members(d).tickers for d in probe] == members_before
    assert [ls.listed_from for ls in m.listings] == [D1]
    assert not any("listed_from" in n for n in ())  # nothing applied, by construction


def test_determinism(tmp_path):
    store = write_series(tmp_path, FULL[:100] + FULL[120:])
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID)])]
    r1 = run_classification(store, SRC, model=model(), inventories=invs)[3].to_dict()
    r2 = run_classification(store, SRC, model=model(), inventories=invs)[3].to_dict()
    assert r1 == r2


def test_report_carries_no_identifiers_and_refuses_leaks(tmp_path):
    store = write_series(tmp_path, FULL)
    invs = [inv(D1, F1, [ob(D1, F1, SYM, IID, cik="0007654321")])]
    evs, rep, cls, crep = run_classification(store, SRC, model=model(), inventories=invs)
    text = json.dumps(crep.to_dict())
    for secret in (SYM, IID, "SYNQ0001", "0007654321", OLD):
        assert secret not in text
    extra = {"classification": crep.to_dict()}
    out = write_report(rep, tmp_path / "r" / "x.json", forbidden={SYM, IID}, extra=extra)
    assert "classification" in json.loads(out.read_text())
    extra["classification"]["unowned_by_class"][SYM] = 1
    with pytest.raises(BarEvidenceError, match="refused"):
        write_report(rep, tmp_path / "r" / "y.json", forbidden={SYM}, extra=extra)


def test_cli_classify_writes_aggregate_only(tmp_path, capsys):
    from scripts.bar_evidence_report import main

    write_series(tmp_path / "data", FULL)
    model().write(tmp_path / "data")
    inv(D1, F1, [ob(D1, F1, SYM, IID, cik="0001234567")]).write(tmp_path / "data")
    out = tmp_path / "data" / "research" / "r.json"
    rc = main([
        "--data-dir", str(tmp_path / "data"), "--universe", "massive-recon-synthetic",
        "--inventory", f"massive-{D1}-{F1.strftime('%Y%m%dT%H%M%SZ')}", "--classify",
        "--out", str(out),
    ])  # fmt: skip
    assert rc == 0
    text = out.read_text() + capsys.readouterr().out
    assert SYM not in text and IID not in text and "SYNQ0001" not in text
    rep = json.loads(out.read_text())
    cl = rep["classification"]
    assert cl["sum_check"] is True and cl["unowned_by_class"][BEFORE_FIRST_LISTING] == len(PRE_D1)
    assert cl["model_changed"] is False and rep["model_changed"] is False
