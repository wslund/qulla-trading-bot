# WORKFLOW – dagligt arbetsflöde (v0.1)

Senast uppdaterad: 2026-12-21. Kod: `src/tradingbot/workflow/`, CLI: `scripts/qulla.py`, tester: `tests/test_workflow.py`.
Inga order, ingen paper trading och inga mäklaranrop. Planerna är preliminära och kräver manuell granskning.

## Körning

```fish
uv run python scripts/qulla.py demo                      # syntetisk marknad, full rapport
uv run python scripts/qulla.py demo --days 3             # tre sessioner; bevakningslistan uppdateras
uv run python scripts/qulla.py register --alpaca-source alpaca_assets_paper   # register från U0 (ingen nätverkstrafik)
uv run python scripts/qulla.py fetch --start 2025-06-01 --end 2026-12-18      # torrkörning: visar plan
uv run python scripts/qulla.py daily --source alpaca --asof 2026-12-18 --register latest --index SPY --split-policy infer_clean
```

`fetch --execute` gör riktiga anrop och kräver ägarens godkännande (Q-013). Hårt tak: `--max-calls` (60 som standard). Urvalet görs med `--symbols-file` eller `--sample N --seed S` (deterministiskt). Planen sparas i `fetch/last_plan.json`. Utdata hamnar under `data/workflow/` (ignoreras av git).

## Flöde (körs efter stängning dag D, planerar D+1)

1. **Data** (`marketdata.py`, `prepare.py`): adapter → serierna klipps vid D. Avvisas med uttryckligt skäl: `no_data`, `stale_no_bar_on_asof`, `quality_fail`, `insufficient_history`, `splits_unknown`, `split_like_jump_unknown_splits`, `below_min_price` och `illiquid`. Trösklarna pris ≥ 2 USD och median-dollaromsättning ≥ 2 MUSD är [T] och inte dokumenterade. Split-policy `require` (standard) avvisar serier utan splitdata. `infer_clean` antar inga splittar bara om ingen splitliknande kurshopp finns, och flaggar i så fall `splits_assumed_none`.
2. **Marknadsläge** (`context.py`): indexets SMA-varianter [H] samt bredd (andel över SMA20/50, nya 20-dagarshögsta). Detta rapporteras men blockerar inget, utom med `--regime-gate`.
3. **Ledare**: percentil för 1/3/6 månader, topp 2 % [D]. Under 200 serier visas topp 20 och flaggan `small_universe`.
4. **Setups** (`setups.py`):

   | Setup | Status |
   |---|---|
   | Breakout | Befintlig scanner och nivåer. *Partial*: dagligt stoppköp i stället för ORH. |
   | EP | Gap ≥ 10 % [D] och volym ≥ 3× snittet [A]. *Partial*: katalysator, tidig volym och ORH saknas. |
   | Parabolic short | *Signal only*: blankning på ISK är inte verifierad (Q-012), intradagsdata och börsvärde saknas. |
   | Parabolic long | *Signal only*. |

5. **Poäng och planer** (`plans.py`): regelpoäng 0–100 [A] som bara används för sortering. Entry = nivå × (1 + slippage); stop = max(referens-stop, entry × (1 − ADR)); storleken räknas med `risk/sizing.position_size`. Portföljkontrollen utgår från en tom bok och följer gränserna i RISK_MODEL §3.
6. **Bevakningslista** (`watchlist.py`): setups, nära breakouts (en regel kvar) och ledare. Den uppdateras bara framåt i tid och utgår efter 10 sessioner utan ny kvalificering.
7. **Lagring** (`daily.py`): `runs/<D>/<run_id>/` innehåller report.md, summary.json (konfiguration, git-commit, fingeravtryck av indata, funktionsstatus), parquet-tabeller och en kopia av bevakningslistan. Ingen körkatalog skrivs över.
8. **Läge och skugglogg**: läget bestäms av den verkliga klockan och kan aldrig sättas av anroparen.

   | Läge | När |
   |---|---|
   | `live_shadow` | Efter stängning D (16:00 New York) och före öppning D+1 (09:30 New York), på riktig data och utan injicerad klocka. |
   | `replay` | Efter öppning D+1. Aldrig evidens. |
   | `provisional_before_close` | Före stängning dag D. |
   | `test_not_live` | Syntetisk data eller injicerad klocka. |

   Bara `live_shadow` skrivs till `shadow/live_shadow.jsonl`; allt annat går till `shadow/not_live.jsonl`. Båda filerna är hashkedjade (`prev_sha256`), så att ändrade eller infogade rader kan upptäckas (`daily.verify_chain`). Den som styr maskinens klocka kan fortfarande bakdatera. Extern tidsstämpling, till exempel att logghashen pushas före öppning, är ett senare steg.
9. **Exekveringsstatus**: ingen plan i v0.1 är exekveringsklar (`execution_ready = false`). Planer för PARTIELLA setups har `plan_grade = review_only_partial`. Setups som är ENDAST SIGNAL har `reference_only`, utan antal aktier. Rapporten visar detta överst och vid varje setup.

## Universum: tre slag som aldrig blandas

- **Dagens lista** (register från U0) har graden `current_listing_not_pit`. Den kan inte användas för historiska beslut (D-027).
- **Framåtarkiverade ögonblicksbilder** (`register/<stämpel>/`, sparas alltid) är den enda vägen till PIT-evidens.
- **Rekonstruerade universum** (Massive) är `effective_dated_reconstructed` och används aldrig för utvärdering.

Varje rapport visar graden överst. Den syntetiska marknaden (`synthetic.py`) är ett funktionstest och ingen marknadsinformation.

## AI-val

**Valet är en hybrid.** Detektion och risk sköts av regler, eftersom gap, prior move och stop är mätbara och dokumenterade. Skönsbedömningar ("tight", "ren", katalysatorns kvalitet) tas om hand av en senare modell. Kroken heter `plans.Scorer`: den tar emot samma `Setup` och returnerar poäng och komponenter, och kan därför köras i skugga bredvid `RuleQualityScorer` utan ombyggnad. Indata till den kommer från `labeling.window.pit_window`. En lokal modell (RTX 5060 Ti 16 GB) kopplas in som en separat tjänst. Inga ramverk eller vikter installeras i v0.1 (se `AI_FEASIBILITY.md`).

## Saknas (se rapportens avsnitt 7)

- Intradagsentry (ORH/ORL)
- Pre-market-gappers
- Nyheter och katalysatorer
- Börsvärde
- Splittar via Alpaca corporate actions
- PIT-universum
- Befintliga positioner och hantering (delvinster, trailing stop)
