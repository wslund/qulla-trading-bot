"""U2B-FREE-4C: read-only identity diagnostics. Synthetic inventories only; the linking,
the models and their membership must come out untouched."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from tradingbot.backtesting.universe import RESEARCH, PointInTimeUniverse
from tradingbot.data.universe_build import ModelPolicy, quarantine_reasons, timeline_to_model
from tradingbot.data.universe_diagnostics import (
    FIGI_TO_FIGI_DOCUMENTED,
    FIGI_TO_FIGI_UNEXPLAINED,
    FIGI_TO_SURROGATE,
    PREV_ACTIVE_OTHER_TICKER,
    PREV_INACTIVE_LATER,
    PREV_INACTIVE_ON_OR_BEFORE,
    PREV_NOT_OBSERVED,
    REUSE_KINDS,
    SAME_DATE,
    SURROGATE_SUCCESSION,
    SURROGATE_TO_FIGI,
    TRANSITIONS,
    DiagnosticsError,
    forbidden_identifiers,
    link_diagnostics,
    reuse_pairs,
    run_diagnostics,
    write_diagnostics,
)
from tradingbot.data.universe_massive import DERIVED, EXACT, UNCERTAIN
from tradingbot.data.universe_timeline import link_inventories

from .test_universe_timeline import D1, D2, D3, F1, F2, F3, inv, ob

DATES = [D1, D2, D3]
FETCH = [F1, F2, F3]


def sur(eff, fetched, ticker, *, active=True, cik="0000000009"):
    """A FIGI-less row as build_inventory would id it: MSV-<ticker>-<state>-<date>."""
    state = "active" if active else "inactive"
    return ob(
        eff, fetched, ticker, f"MSV-{ticker}-{state}-{eff.isoformat()}",
        active=active, conf=UNCERTAIN, src="surrogate", cik=cik, flags=("no_figi",),
    )  # fmt: skip


def figi(eff, fetched, ticker, n, **kw):
    return ob(eff, fetched, ticker, f"FIGI-SYN{n:04d}", **kw)


def diag_for(invs, policy=None):
    tls, link = link_inventories(invs)
    return tls, link, link_diagnostics(tls, link, invs, policy)


# --- surrogates stay separate; observation groups are diagnostics only -------------------------


def test_same_figiless_ticker_on_three_dates_stays_three_identities():
    invs = [inv(d, f, [sur(d, f, "SURQ")]) for d, f in zip(DATES, FETCH, strict=True)]
    tls, link, diag = diag_for(invs)
    assert len(tls) == 3 and len({t.instrument_id for t in tls}) == 3
    assert all("surrogate_unlinked" in t.flags and t.link_confidence == UNCERTAIN for t in tls)
    assert diag.timelines_by_source_confidence["surrogate"][UNCERTAIN] == 3
    assert diag.quarantined_by_source_confidence["surrogate"][UNCERTAIN] == 3
    assert diag.observation_groups["groups"] == 1
    assert diag.observation_groups["by_dates_seen"] == {"1": 0, "2": 0, "3": 1}
    assert diag.observation_groups["by_state"] == {"active": 1}
    assert diag.surrogate_rows_by_date == {
        d.isoformat(): {"active": 1, "inactive": 0} for d in DATES
    }
    assert "not a verified instrument" in diag.observation_groups["note"]
    model, rep = timeline_to_model(tls, link, ModelPolicy(allow_sparse=True))
    assert model.instruments == []  # the group never becomes an instrument


def test_observation_group_with_same_cik_is_still_not_merged():
    invs = [inv(d, f, [sur(d, f, "SURQ", cik="0009")]) for d, f in zip(DATES, FETCH, strict=True)]
    tls, link, diag = diag_for(invs)
    assert len(tls) == 3 and diag.observation_groups["cik_varies"] == 0
    assert diag.observation_groups["cik_missing"] == 0
    # same ticker, different CIK over time: counted, never resolved
    invs2 = [
        inv(D1, F1, [sur(D1, F1, "SURQ", cik="0001")]),
        inv(D2, F2, [sur(D2, F2, "SURQ", cik="0002")]),
        inv(D3, F3, [sur(D3, F3, "SURQ", cik=None)]),
    ]
    tls2, _, diag2 = diag_for(invs2)
    assert len(tls2) == 3 and diag2.observation_groups["cik_varies"] == 1


# --- reuse pair kinds ---------------------------------------------------------------------------


def test_surrogate_succession_is_neither_reuse_nor_false_positive():
    invs = [inv(d, f, [sur(d, f, "SURQ")]) for d, f in zip(DATES, FETCH, strict=True)]
    tls, link, diag = diag_for(invs)
    assert diag.reuse["pairs_by_kind"][SURROGATE_SUCCESSION] == 2
    assert diag.reuse["tickers_by_kind"][SURROGATE_SUCCESSION] == 1
    assert diag.reuse["timelines_flagged_unverified"] == 3  # the existing flag is untouched
    assert all("ticker_reused_unverified" in t.flags for t in tls)
    assert sum(diag.reuse["pairs_by_kind"].values()) == diag.reuse["pairs_total"] == 2


def test_figi_to_figi_documented_vs_unexplained_and_cik_relation():
    # A active on D1, never seen inactive, B active on D3 on the same ticker: unexplained
    invs = [
        inv(D1, F1, [figi(D1, F1, "TKQ", 1, cik="0001")]),
        inv(D3, F3, [figi(D3, F3, "TKQ", 2, cik="0002")]),
    ]
    tls, link, diag = diag_for(invs)
    assert diag.reuse["pairs_by_kind"][FIGI_TO_FIGI_UNEXPLAINED] == 1
    assert diag.reuse["figi_to_figi_by_cik_relation"] == {
        f"{FIGI_TO_FIGI_UNEXPLAINED}:different": 1
    }
    assert all("ticker_reused_unverified" in t.flags for t in tls)
    # A seen inactive on D2 before B appears: documented
    invs2 = [
        inv(D1, F1, [figi(D1, F1, "TKQ", 1)]),
        inv(D2, F2, [figi(D2, F2, "TKQ", 1, active=False, delisted=D2 - timedelta(days=5))]),
        inv(D3, F3, [figi(D3, F3, "TKQ", 2)]),
    ]
    tls2, _, diag2 = diag_for(invs2)
    assert diag2.reuse["pairs_by_kind"][FIGI_TO_FIGI_DOCUMENTED] == 1
    assert diag2.reuse["pairs_by_kind"][FIGI_TO_FIGI_UNEXPLAINED] == 0
    assert diag2.reuse["figi_to_figi_by_cik_relation"] == {f"{FIGI_TO_FIGI_DOCUMENTED}:same": 1}
    assert not any("ticker_reused_unverified" in t.flags for t in tls2)


def test_mixed_surrogate_and_figi_pairs_are_named_by_direction():
    invs = [
        inv(D1, F1, [sur(D1, F1, "TKQ")]),
        inv(D2, F2, [figi(D2, F2, "TKQ", 1)]),
        inv(D3, F3, [sur(D3, F3, "TKQ")]),
    ]
    tls, link, diag = diag_for(invs)
    assert diag.reuse["pairs_by_kind"][SURROGATE_TO_FIGI] == 1
    assert diag.reuse["pairs_by_kind"][FIGI_TO_SURROGATE] == 1
    assert diag.reuse["pairs_by_kind"][SURROGATE_SUCCESSION] == 0
    prs = reuse_pairs(tls)
    assert [p.kind for p in prs] == [SURROGATE_TO_FIGI, FIGI_TO_SURROGATE]
    assert set(REUSE_KINDS) == set(diag.reuse["pairs_by_kind"])
    # the FIGI timeline keeps exact confidence: symbol continuity upgrades nothing
    a = next(t for t in tls if t.instrument_id == "FIGI-SYN0001")
    assert a.link_confidence == EXACT and len(a.dates_observed) == 1


# --- counts per source and confidence, directly -----------------------------------------------


def test_source_confidence_grid_sums_to_totals():
    invs = [
        inv(
            D1,
            F1,
            [
                figi(D1, F1, "AAQ", 1),
                ob(D1, F1, "BBQ", "CFIGI-SYNC01", conf=DERIVED, src="composite_figi"),
                sur(D1, F1, "CCQ"),
                figi(D1, F1, "DDQ", 4, conf=UNCERTAIN, flags=("figi_shared",)),
                figi(D1, F1, "DDQ", 4, conf=UNCERTAIN, active=False, flags=("figi_shared",)),
            ],
        ),  # fmt: skip
        inv(D2, F2, [figi(D2, F2, "AAQ", 1), sur(D2, F2, "CCQ")]),
    ]
    tls, link, diag = diag_for(invs)
    grid = diag.timelines_by_source_confidence
    assert grid["share_class_figi"] == {EXACT: 1, DERIVED: 0, UNCERTAIN: 1}
    assert grid["composite_figi"] == {EXACT: 0, DERIVED: 1, UNCERTAIN: 0}
    assert grid["surrogate"] == {EXACT: 0, DERIVED: 0, UNCERTAIN: 2}
    assert sum(sum(r.values()) for r in grid.values()) == diag.timelines_total == 5
    q = diag.quarantined_by_source_confidence
    assert sum(sum(r.values()) for r in q.values()) == diag.quarantined_total
    assert diag.quarantined_total + diag.eligible_total == diag.timelines_total
    assert q["share_class_figi"][EXACT] == 0 and diag.eligible_total == 1
    assert diag.figi_coverage_by_date[D1.isoformat()] == {
        "rows": 5, "share_class_figi": 3, "composite_only": 1, "none": 1,
        "share_class_figi_share": 0.6,
    }  # fmt: skip


def test_quarantine_reasons_among_exact_and_overlap():
    invs = [
        inv(D1, F1, [figi(D1, F1, "AAQ", 1, exch="XNAS")]),
        inv(D2, F2, [figi(D2, F2, "AAQ", 1, exch="XNYS")]),  # attribute_changed, still exact
        inv(D3, F3, [figi(D3, F3, "AAQ", 1, exch="XNYS", cik="2")]),  # cik_conflict → uncertain
    ]
    tls, link, diag = diag_for(invs)
    tl = tls[0]
    rs = quarantine_reasons(tl, ModelPolicy())
    assert "attribute_changed" in rs and "cik_conflict" in rs and "confidence_uncertain" in rs
    assert diag.quarantine_reasons_by_confidence[UNCERTAIN]["cik_conflict"] == 1
    assert diag.quarantine_reasons_by_confidence[EXACT] == {}
    assert diag.quarantine_single_reason == {}
    assert diag.quarantine_reason_cooccurrence["attribute_changed|cik_conflict"] == 1
    assert sum(diag.quarantine_reason_counts.values()) > diag.quarantined_total  # overlap
    assert diag.reasons_overlap is True
    invs2 = [
        inv(D1, F1, [figi(D1, F1, "AAQ", 1, exch="XNAS")]),
        inv(D2, F2, [figi(D2, F2, "AAQ", 1, exch="XNYS")]),
    ]
    _, _, diag2 = diag_for(invs2)
    assert diag2.quarantine_reasons_by_confidence[EXACT] == {"attribute_changed": 1}
    assert diag2.quarantine_single_reason == {"attribute_changed": 1}


# --- invariants ---------------------------------------------------------------------------------


def test_models_membership_and_listed_from_untouched_and_deterministic():
    invs = [
        inv(D1, F1, [figi(D1, F1, "AAQ", 1), sur(D1, F1, "SURQ")]),
        inv(D2, F2, [figi(D2, F2, "AAQ", 1), sur(D2, F2, "SURQ")]),
        inv(D3, F3, [figi(D3, F3, "AAQ", 1), sur(D3, F3, "SURQ")]),
    ]
    tls, link = link_inventories(invs)
    model, _ = timeline_to_model(tls, link, ModelPolicy(allow_sparse=True))
    before = model.checksum()
    flags_before = [t.flags for t in tls]
    u = PointInTimeUniverse(model, mode=RESEARCH)
    probe = [D1, D2, D3]
    members_before = [u.members(d).tickers for d in probe]
    d1 = link_diagnostics(tls, link, invs).to_dict()
    d2 = run_diagnostics(invs)[2].to_dict()
    assert d1 == d2
    assert model.checksum() == before
    assert [t.flags for t in tls] == flags_before
    assert [u.members(d).tickers for d in probe] == members_before
    assert [ls.listed_from for ls in model.listings] == [D1]
    assert d1["model_changed"] is False and d1["linking_changed"] is False
    assert d1["point_in_time"] is False and d1["pit_verified"] is False


def test_report_has_no_identifiers_and_refuses_leaks(tmp_path):
    invs = [
        inv(D1, F1, [figi(D1, F1, "AAQ", 1, cik="0001234567"), sur(D1, F1, "SURQ", cik="0007")]),
        inv(D2, F2, [figi(D2, F2, "AAQ", 1, cik="0001234567")]),
    ]
    _, _, diag = run_diagnostics(invs)
    forbidden = forbidden_identifiers(invs)
    assert {"AAQ", "SURQ", "FIGI-SYN0001", "SYN0001", "0001234567", "0007"} <= forbidden
    text = json.dumps(diag.to_dict())
    for secret in forbidden:
        assert secret not in text
    out = write_diagnostics(diag, tmp_path / "r" / "d.json", forbidden)
    assert json.loads(out.read_text())["timelines_total"] == 2
    diag.reuse["AAQ"] = 1
    with pytest.raises(DiagnosticsError, match="refused"):
        write_diagnostics(diag, tmp_path / "r" / "e.json", forbidden)


def test_revisions_not_used_by_the_link_are_ignored_for_coverage():
    invs = [
        inv(D1, F1, [figi(D1, F1, "AAQ", 1)]),
        inv(D1, F2, [figi(D1, F2, "AAQ", 1), sur(D1, F2, "SURQ")]),  # later revision wins
    ]
    _, link, diag = diag_for(invs)
    assert link.revisions_skipped[D1.isoformat()] == [F1.isoformat()]
    assert diag.figi_coverage_by_date[D1.isoformat()]["rows"] == 2
    assert diag.surrogate_rows_by_date[D1.isoformat()] == {"active": 1, "inactive": 0}


def test_cli_writes_aggregate_and_prints_short_summary(tmp_path, capsys):
    from scripts.universe_diagnostics import main

    root = tmp_path / "data"
    versions = []
    for d, f in zip(DATES, FETCH, strict=True):
        i = inv(d, f, [figi(d, f, "AAQ", 1, cik="0001234567"), sur(d, f, "SURQ")])
        i.write(root)
        versions.append(i.version)
    out = root / "research" / "d.json"
    argv = ["--data-dir", str(root), "--out", str(out)]
    for v in versions:
        argv += ["--inventory", v]
    assert main(argv) == 0
    printed = capsys.readouterr().out
    text = printed + out.read_text()
    for secret in ("AAQ", "SURQ", "SYN0001", "0001234567", "MSV-"):
        assert secret not in text
    rep = json.loads(out.read_text())
    assert rep["timelines_total"] == 4 and rep["observation_groups"]["groups"] == 1
    assert rep["reuse"]["pairs_by_kind"][SURROGATE_SUCCESSION] == 2
    assert printed.count("\n") < 30


# --- U2B-FREE-4E: reason sets, FIGI → FIGI transitions, composite conflicts ---------------------


def _unexplained(diag):
    return diag.figi_to_figi_breakdown["figi_to_figi_unexplained"]


def test_same_date_figi_conflict_is_a_same_date_transition():
    invs = [inv(D1, F1, [figi(D1, F1, "TKQ", 1), figi(D1, F1, "TKQ", 2)])]
    tls, link, diag = diag_for(invs)
    b = _unexplained(diag)
    assert b["pairs"] == 1 and b["by_transition"][SAME_DATE] == 1
    assert b["by_days_between"] == {"0": 1}
    assert all("ambiguous_ticker" not in t.flags for t in tls)  # the inventory sets that flag
    assert all("ticker_reused_unverified" in t.flags for t in tls)  # flags untouched


def test_previous_owner_active_under_another_ticker_stays_unexplained():
    invs = [
        inv(D1, F1, [figi(D1, F1, "TKQ", 1)]),
        inv(D2, F2, [figi(D2, F2, "NEWQ", 1), figi(D2, F2, "TKQ", 2)]),
    ]
    tls, link, diag = diag_for(invs)
    b = _unexplained(diag)
    assert b["pairs"] == 1 and b["by_transition"][PREV_ACTIVE_OTHER_TICKER] == 1
    assert b["previous_owner_has_ticker_change_bound"] == 1
    assert b["by_days_between"] == {"101-200": 1}
    a = next(t for t in tls if t.instrument_id == "FIGI-SYN0001")
    assert "ticker_reused_unverified" in a.flags  # no rule change: still quarantined
    assert quarantine_reasons(a, ModelPolicy()) != []


def test_previous_owner_not_observed_vs_inactive_later_vs_documented():
    gone = [inv(D1, F1, [figi(D1, F1, "TKQ", 1)]), inv(D2, F2, [figi(D2, F2, "TKQ", 2)])]
    _, _, d_gone = diag_for(gone)
    assert _unexplained(d_gone)["by_transition"][PREV_NOT_OBSERVED] == 1
    later = gone + [inv(D3, F3, [figi(D3, F3, "TKQ", 1, active=False, delisted=D2)])]
    _, _, d_later = diag_for(later)
    assert _unexplained(d_later)["by_transition"][PREV_INACTIVE_LATER] == 1
    assert _unexplained(d_later)["by_transition"][PREV_NOT_OBSERVED] == 0
    documented = [
        inv(D1, F1, [figi(D1, F1, "TKQ", 1)]),
        inv(D2, F2, [figi(D2, F2, "TKQ", 1, active=False, delisted=D2 - timedelta(days=1))]),
        inv(D3, F3, [figi(D3, F3, "TKQ", 2)]),
    ]
    _, _, d_doc = diag_for(documented)
    doc = d_doc.figi_to_figi_breakdown["figi_to_figi_documented_inactive"]
    assert doc["pairs"] == 1 and doc["by_transition"][PREV_INACTIVE_ON_OR_BEFORE] == 1
    assert _unexplained(d_doc)["pairs"] == 0
    for b in (doc, _unexplained(d_doc)):
        assert set(b["by_transition"]) == set(TRANSITIONS)
        assert sum(b["by_transition"].values()) == b["pairs"]


def test_reason_sets_partition_quarantined_timelines_per_confidence():
    a1, a2 = figi(D1, F1, "AAQ", 1, exch="XNAS"), figi(D2, F2, "AAQ", 1, exch="XNYS")
    invs = [
        inv(D1, F1, [a1, figi(D1, F1, "BBQ", 2), sur(D1, F1, "SQ")]),
        inv(D2, F2, [a2, figi(D2, F2, "CCQ", 2), sur(D2, F2, "SQ")]),
    ]
    tls, link, diag = diag_for(invs)
    ex = diag.reason_set_by_confidence[EXACT]
    assert (
        ex == {"attribute_changed": 1, "ticker_reused_unverified": 0} or "attribute_changed" in ex
    )
    assert sum(ex.values()) == diag.quarantined_by_source_confidence["share_class_figi"][EXACT]
    un = diag.reason_set_by_confidence[UNCERTAIN]
    assert sum(un.values()) == diag.quarantined_by_source_confidence["surrogate"][UNCERTAIN]
    assert diag.reason_set_sum_check is True
    # overlapping reasons: counted once as a set, several times in the per-reason counts
    sets_total = sum(sum(v.values()) for v in diag.reason_set_by_confidence.values())
    assert sets_total == diag.quarantined_total
    assert sum(diag.quarantine_reason_counts.values()) >= sets_total


def test_composite_figi_conflict_with_and_without_attribute_change():
    a1, a2 = (
        figi(D1, F1, "AAQ", 1, cf="C1", exch="XNAS"),
        figi(D2, F2, "AAQ", 1, cf="C2", exch="XNYS"),
    )
    invs = [
        inv(D1, F1, [a1, figi(D1, F1, "BBQ", 2, cf="C1")]),
        inv(D2, F2, [a2, figi(D2, F2, "BBQ", 2, cf="C3")]),
    ]
    tls, link, diag = diag_for(invs)
    c = diag.composite_figi_conflict
    assert c["timelines"] == 2
    assert c["with_attribute_change"] == 1 and c["without_attribute_change"] == 1


def test_4e_measures_are_deterministic_and_identifier_free(tmp_path):
    c1, c2 = "0001234567", "0007654321"
    invs = [
        inv(D1, F1, [figi(D1, F1, "TKQ", 1, cik=c1)]),
        inv(D2, F2, [figi(D2, F2, "NEWQ", 1, cik=c1), figi(D2, F2, "TKQ", 2, cik=c2)]),
    ]
    tls, link = link_inventories(invs)
    model, _ = timeline_to_model(tls, link, ModelPolicy(allow_sparse=True))
    before, flags = model.checksum(), [t.flags for t in tls]
    d1 = run_diagnostics(invs)[2].to_dict()
    d2 = run_diagnostics(invs)[2].to_dict()
    assert d1 == d2 and model.checksum() == before and [t.flags for t in tls] == flags
    text = json.dumps(d1)
    for secret in forbidden_identifiers(invs):
        assert secret not in text
    out = write_diagnostics(
        run_diagnostics(invs)[2], tmp_path / "d.json", forbidden_identifiers(invs)
    )
    assert "figi_to_figi_breakdown" in json.loads(out.read_text())
