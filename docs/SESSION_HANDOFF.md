# SESSION_HANDOFF

Senast uppdaterad: 2026-12-21 (Claude, Build Fast: dagligt arbetsflöde v0.1). Skrivs över i slutet av varje chatt. Max en sida.

## Status
Main `2c3b1be` (PR #55: metodgenomgång, gap-analys, `leaders`/`regime`/`labeling`). **Gren `claude/q013-market-coverage`** (lokal, ej pushad): första körbara dagliga arbetsflöde, `docs/WORKFLOW.md`.
- Ny kod (additiv): `src/tradingbot/workflow/` (adapter, dataförberedelse, marknadsläge, ledare, setups breakout/EP/parabolic, poäng, planer och risk, bevakningslista, rapport, körlagring och skugglogg, register från U0, återupptagbar hämtning), CLI `scripts/qulla.py` (demo, daily, register, fetch), syntetisk marknad.
- Befintlig strategi, regler, risk och versioner är oförändrade. Tester: 547 godkända (527 + 20 nya). Ruff lint och format rent.
- Ingen riktig datahämtning har gjorts. `fetch` är en torrkörning utan `--execute`.

## Viktigaste fynd
1. Processen börjar hos Qullamaggie med tvärsnittsscan (topp 1–2 % 1/3/6 mån); projektet har ~20 lokala serier → ingen ledarscan möjlig (M1, Q-013).
2. 0 kr ger inget PIT-universum bakåt; skuggläge framåt på U0 (M3) är enda vägen till evidens.
3. G-S1: prior move krymper med konsolideringens ålder. G-S2: breakoutnivån exkluderar toppdagens high.
4. FAQ: risk oftast 0,3–0,5 %, position 5–25 % – saknas i RISK_MODEL §1.

## Nästa steg
1. Ägarbeslut D-028 och Q-013. Därefter `register` och `fetch --execute` i små steg (`--max-symbols`) och `daily` på riktig data. Splitkälla: Alpaca corporate actions (schemat är inte verifierat).
2. F-003-registrering: skuggläge med `qulla.py daily` före öppning (`live_shadow`-poster i `shadow/live_shadow.jsonl`).
3. Märkningsverktyg (rendering av `pit_window`) + Q-014.
4. F-002: ägarbeslut om hantering av kvalitetsstoppet (oförändrat öppet).
5. Kvarstående från tidigare handoff (oförändrade): minutdata – öppna verifieringspunkter (historikstart, rate limit, SIVB, dubbelhämtning för sena korrigeringar; `DATA_PILOT.md` §8, `STEP3_DESIGN.md` §9); Q-009 volymdefinition och D-010 volymkälla (föreslagen) – `DATA_PILOT.md` §10.2; MSFT 2020-03-18 stängningskurs olöst – `DATA_PILOT.md` §10.1; point-in-time-universum (Q-002) blockerar fortfarande tolkning enligt D-012.

## Filer att bifoga i nästa chatt
- Alltid: denna fil. Metod: `QULLAMAGGIE_METHOD.md`, `GAP_ANALYSIS.md`. AI: `AI_FEASIBILITY.md`. Övrigt som tidigare (`STRATEGY_SPEC.md`, `RISK_MODEL.md`, `PORTFOLIO_DESIGN.md`, `DECISIONS.md`).
