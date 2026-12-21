"""Markdown daily report (Swedish, like the project docs)."""

from __future__ import annotations

import pandas as pd

from tradingbot.scanner.rules import RULE_TAGS
from tradingbot.workflow.marketdata import GRADE_CURRENT_LISTING, GRADE_LOCAL_STORE, GRADE_SYNTHETIC

GRADE_TEXT = {
    GRADE_SYNTHETIC: "SYNTETISK DATA – ingen marknadsinformation, endast funktionstest.",
    GRADE_LOCAL_STORE: "Lokalt lagrade serier – urvalet är inte ett verifierat universum.",
    GRADE_CURRENT_LISTING: "Dagens noteringslista – INTE ett historiskt (PIT) universum; "
    "överlevnadsbias vid historiska datum.",
}

MODE_TEXT = {
    "live_shadow": "LIVE_SHADOW – förhandsregistrerat beslut (skrivet efter stängning D, före "
    "öppning D+1, verklig klocka).",
    "replay": "REPLAY – historisk omkörning efter beslutsdagens öppning. Inget förhandsbeslut, "
    "aldrig evidens.",
    "provisional_before_close": "PROVISORISK – körd före stängning dag D; dagens stapel kan "
    "vara ofullständig. Inget förhandsbeslut.",
    "test_not_live": "TEST – syntetisk data eller injicerad klocka. Inget förhandsbeslut.",
}

CAP_TEXT = {
    "implemented": "implementerad",
    "partial": "PARTIELL",
    "signal_only": "ENDAST SIGNAL",
    "missing": "SAKNAS",
}

STATUS_TEXT = {
    "sized": "storlek beräknad (granskas)",
    "reference_only": "endast referens",
    "stop_invalid": "ogiltig stop",
    "zero_shares": "0 aktier",
    "too_small": "för liten position",
    "blocked_by_regime": "blockerad av marknadsfilter",
}


def _pct(x, d=1) -> str:
    return "–" if x is None or pd.isna(x) else f"{100 * float(x):.{d}f} %"


def _num(x, d=2) -> str:
    return "–" if x is None or pd.isna(x) else f"{float(x):,.{d}f}"


def _table(rows: list[list], head: list[str]) -> str:
    if not rows:
        return "_Inga._\n"
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def render_report(a: dict, s: dict, watch: dict, top_leaders: int = 15) -> str:
    L: list[str] = []
    w = L.append
    w(f"# Daglig rapport – data t.o.m. {s['asof']}, plan för {s['decision_session']}\n")
    w(f"> {GRADE_TEXT.get(s['universe_grade'], s['universe_grade'])}")
    w(
        "> Inga order läggs. Planer är preliminära och kräver manuell granskning. "
        "Resultat här är aldrig verifierad avkastning.\n"
    )
    w(
        "> **Ingen plan i denna rapport är exekveringsklar** (`execution_ready = false`). "
        "Setups märkta PARTIELL saknar dokumenterade delar (t.ex. ORH-entry); "
        "ENDAST SIGNAL ger bara referensnivåer.\n"
    )
    w(f"> Läge: {MODE_TEXT.get(s['mode'], s['mode'])}\n")
    g = s["git"]
    w(
        f"Körning `{s['run_id']}` · källa `{s['source']}` · läge **{s['mode']}** · "
        f"commit `{(g['commit'] or '?')[:10]}`{' (ej rent träd)' if g['dirty'] else ''} · "
        f"fingeravtryck `{s['input_fingerprint'][:16]}`\n"
    )

    # ---- market
    ctx = a["context"]
    w(f"## 1. Marknadsläge: **{ctx['state']}**\n")
    if ctx.get("index"):
        i = ctx["index"]
        w(
            f"Index `{i['ticker']}` (t.o.m. {i['asof_date']}): "
            f"close/SMA10 {_pct(i['close_vs_sma10'])}, "
            f"close/SMA20 {_pct(i['close_vs_sma20'])}, close/SMA50 {_pct(i['close_vs_sma50'])}, "
            f"SMA10/SMA20 {_pct(i['sma10_vs_sma20'])}.\n"
        )
        rows = [[k, {True: "ja", False: "nej", None: "–"}[v]] for k, v in ctx["variants"].items()]
        w(_table(rows, ["Regimvariant [H]", "Tillåter long"]))
    else:
        miss = ctx.get("index_missing")
        w(f"_Inget index tillgängligt{f' ({miss} saknas/avvisat)' if miss else ''}._\n")
    b = ctx.get("breadth") or {}
    if b:
        w(
            f"Bredd (n={b['n']}): över SMA20 {_pct(b['pct_above_sma20'])}, över SMA50 "
            f"{_pct(b['pct_above_sma50'])}, nya 20-dagarshögsta {_pct(b['pct_new_20d_high'])}, "
            f"upp idag {_pct(b['pct_up_day'])}.\n"
        )
    gate = s["config"].get("regime_gate")
    w(f"Marknadsfilter: {'`' + gate + '`' if gate else 'av (endast rapport)'}.\n")

    # ---- leaders
    ld = a["leaders"]
    w("## 2. Momentumledare (1/3/6 mån)\n")
    if a["small_universe"]:
        w(
            f"⚠ Litet universum (< {s['config']['leaders']['min_universe']}): percentilen "
            "'topp 2 %' saknar mening; listan visar topp-N efter sammanvägd percentil.\n"
        )
    if len(ld):
        rows = [
            [
                int(r["rank"]),
                r["ticker"],
                _pct(r["ret_21"]),
                _pct(r["ret_63"]),
                _pct(r["ret_126"]),
                _num(r["composite"], 3),
                "ja" if r["is_leader"] else "",
            ]
            for _, r in ld.head(top_leaders).iterrows()
        ]
        w(_table(rows, ["#", "Ticker", "1 mån", "3 mån", "6 mån", "Percentil", "Ledare"]))
        w(f"Rankade: {len(ld)}; ledare: {int(ld['is_leader'].sum())}.\n")

    # ---- setups and plans
    pl = a["plans"]
    w("## 3. Setups och preliminära planer\n")
    if len(pl):
        pl = pl.sort_values(
            ["setup", "score", "ticker"], ascending=[True, False, True], na_position="last"
        )
        for setup, grp in pl.groupby("setup", sort=False):
            cap = s["capabilities"].get(f"setup_{setup}", {})
            w(
                f"### {setup} ({len(grp)}) – {CAP_TEXT.get(cap.get('status'), '?')}, "
                "ej exekveringsklar\n"
            )
            if cap.get("note"):
                w(f"_{cap['note']}_\n")
            rows = []
            for _, r in grp.iterrows():
                rows.append(
                    [
                        r["ticker"],
                        r["side"],
                        _num(r.get("score"), 0),
                        _num(r.get("entry")),
                        _num(r.get("stop")),
                        _pct(r.get("stop_pct")),
                        "–" if pd.isna(r.get("shares", float("nan"))) else int(r["shares"]),
                        _pct(r.get("risk_pct"), 2),
                        STATUS_TEXT.get(r["status"], r["status"]),
                        r.get("portfolio") if isinstance(r.get("portfolio"), str) else "",
                        r["flags"],
                    ]
                )
            w(
                _table(
                    rows,
                    [
                        "Ticker",
                        "Sida",
                        "Poäng",
                        "Entry",
                        "Stop",
                        "Stop-avst.",
                        "Antal",
                        "Risk",
                        "Status",
                        "Portfölj",
                        "Flaggor",
                    ],
                )
            )
    else:
        w("_Inga setups idag._\n")
    if len(pl) and "risk_pct" in pl:
        ok = pl[pl.get("portfolio") == "within_limits"]
        pp = s["plan_params"]
        lim = pp["limits"]
        w(
            f"**Risk:** {len(ok)} planer inom gränser, sammanlagd planerad risk "
            f"{_pct(ok['risk_pct'].sum(), 2)} av eget kapital "
            f"(tak {_pct(lim['max_open_risk_pct'], 0)} "
            f"öppen risk, max {lim['max_open_positions']} positioner, tom portfölj antagen). "
            f"Eget kapital {_num(pp['equity_usd'])} USD, "
            f"risk/affär {_pct(pp['risk']['risk_per_trade'], 2)}, "
            f"slippage {_pct(pp['slippage'], 1)}, stop högst {pp['adr_stop_mult']}× ADR.\n"
        )

    # ---- watchlist
    ch = s["watchlist_changes"]
    w("## 4. Bevakningslista\n")
    w(
        f"{len(watch['entries'])} poster · nya: {', '.join(ch['added']) or '–'} · "
        f"borttagna: {', '.join(ch['removed']) or '–'}\n"
    )
    rows = [
        [
            tk,
            e["first_added"],
            e["last_qualified"],
            e.get("idle_sessions", 0),
            ", ".join(e["reasons"]),
        ]
        for tk, e in sorted(
            watch["entries"].items(), key=lambda kv: (kv[1].get("idle_sessions", 0), kv[0])
        )[:30]
    ]
    w(_table(rows, ["Ticker", "Tillagd", "Senast kvalificerad", "Sessioner sedan", "Skäl"]))

    # ---- rejections
    w("## 5. Avvisningar\n")
    st = a["statuses"]
    rej = st[~st["accepted"]] if len(st) else st
    if len(rej):
        cnt = rej["reason"].value_counts()
        w(
            _table(
                [
                    [k, int(v), ", ".join(rej.loc[rej["reason"] == k, "symbol"].head(8))]
                    for k, v in cnt.items()
                ],
                ["Dataskäl", "Antal", "Exempel"],
            )
        )
    rf = [[k, v, RULE_TAGS[k]] for k, v in a["rule_failures"].items() if v]
    w("Breakoutregler som fallerade (bland accepterade serier):\n")
    w(_table(rf, ["Regel", "Antal", "Källa"]))
    nm = a["near_misses"]
    if len(nm):
        w("Nära breakout (en regel från kandidat):\n")
        w(
            _table(
                [
                    [r["ticker"], r["failed"], f"{r['rules_passed']}/{r['rules_total']}"]
                    for _, r in nm.iterrows()
                ],
                ["Ticker", "Fallerad regel", "Regler"],
            )
        )

    # ---- data quality
    w("## 6. Datakvalitet\n")
    if len(st):
        flags = st["flags"].explode().dropna()
        w(
            f"Symboler {len(st)} · accepterade {int(st['accepted'].sum())} · "
            f"rader efter asof bortklippta {int(st['dropped_after_asof'].sum())}.\n"
        )
        if len(flags):
            w(_table([[k, int(v)] for k, v in flags.value_counts().items()], ["Flagga", "Antal"]))
    err = a["errors"]
    if len(err):
        w(f"Fel per symbol: {len(err)} (högst 20 visas, alla i errors.parquet).\n")
        w(
            _table(
                [[r["ticker"], r["stage"], r["error"][:100]] for _, r in err.head(20).iterrows()],
                ["Ticker", "Steg", "Fel"],
            )
        )

    # ---- capabilities
    w("## 7. Funktionsstatus\n")
    w(
        _table(
            [
                [k, CAP_TEXT.get(v["status"], v["status"]), v["note"]]
                for k, v in s["capabilities"].items()
            ],
            ["Funktion", "Status", "Kommentar"],
        )
    )
    return "\n".join(L)
