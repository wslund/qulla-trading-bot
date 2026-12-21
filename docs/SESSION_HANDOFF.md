# SESSION_HANDOFF

Senast uppdaterad: 2026-12-21 (Claude, metodgenomgång M0). Skrivs över i slutet av varje chatt. Max en sida.

## Status
Main `8ff8461` (F-002C mergad, kvalitetsstoppet utlöst; inget hypotesutfall, `Beslut/nästa steg` i F-002 tomt). **Gren `claude/qulla-development`** (ej pushad, ej mergad): metodgenomgång mot Qullamaggies förstahandskällor och gap-analys.
- Nya dokument: `QULLAMAGGIE_METHOD.md` (källbelagd process: marknad, ledarurval, breakout, EP, parabolic, risk, hantering, rutin; D/T/A/O-taggar), `GAP_ANALYSIS.md` (10 frågor, G-S1/G-S2, milstolpar M0–M7), `AI_FEASIBILITY.md` (A–D, märkningsprotokoll, läckskydd, RTX 5060 Ti).
- Ny kod (additiv, ingen regelpåverkan): `scanner/leaders.py`, `scanner/regime.py`, `labeling/window.py`, `labeling/labels.py`; karaktäriseringstester G-S1/G-S2. Tester (uppmätt): med `viz` 527 godkända, 0 överhoppade (508 befintliga + 19 nya); utan `viz` 521 godkända, 2 överhoppade (6 graftester döljs). Ruff lint och format rent. Inga versionskonstanter ändrade.
- DECISIONS: Q-011–Q-014 öppna; D-028 föreslagen.
- Lokal `.venv` skapad offline från uv-cache, inklusive `viz` (ägarens godkännande 2026-12-21).

## Viktigaste fynd
1. Processen börjar hos Qullamaggie med tvärsnittsscan (topp 1–2 % 1/3/6 mån); projektet har ~20 lokala serier → ingen ledarscan möjlig (M1, Q-013).
2. 0 kr ger inget PIT-universum bakåt; skuggläge framåt på U0 (M3) är enda vägen till evidens.
3. G-S1: prior move krymper med konsolideringens ålder. G-S2: breakoutnivån exkluderar toppdagens high.
4. FAQ: risk oftast 0,3–0,5 %, position 5–25 % – saknas i RISK_MODEL §1.

## Nästa steg
1. Ägarbeslut D-028 och Q-013 (bredd: hämtning från Alpaca, 0 kr).
2. F-003-registrering: skuggläge (prospektiva, tidsstämplade beslut).
3. Märkningsverktyg (rendering av `pit_window`) + Q-014.
4. F-002: ägarbeslut om hantering av kvalitetsstoppet (oförändrat öppet).
5. Kvarstående från tidigare handoff (oförändrade): minutdata – öppna verifieringspunkter (historikstart, rate limit, SIVB, dubbelhämtning för sena korrigeringar; `DATA_PILOT.md` §8, `STEP3_DESIGN.md` §9); Q-009 volymdefinition och D-010 volymkälla (föreslagen) – `DATA_PILOT.md` §10.2; MSFT 2020-03-18 stängningskurs olöst – `DATA_PILOT.md` §10.1; point-in-time-universum (Q-002) blockerar fortfarande tolkning enligt D-012.

## Filer att bifoga i nästa chatt
- Alltid: denna fil. Metod: `QULLAMAGGIE_METHOD.md`, `GAP_ANALYSIS.md`. AI: `AI_FEASIBILITY.md`. Övrigt som tidigare (`STRATEGY_SPEC.md`, `RISK_MODEL.md`, `PORTFOLIO_DESIGN.md`, `DECISIONS.md`).
