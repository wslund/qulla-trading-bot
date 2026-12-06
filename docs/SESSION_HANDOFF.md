# SESSION_HANDOFF

Senast uppdaterad: 2026-12-06 (Claude, U2B-FREE-3C-2b). Skrivs över i slutet av varje chatt. Max en sida.

## Status
3a–3f och 3e mergade (PR #14–#20). ORB-pilot (16 aktier, 10k, 1 %): 6 affärer, +9,93 USD, 15 `orb_incomplete` (31/75 öppningsminuter saknas, bl.a. SMCI/CELH) – femminutersregeln behålls. PORTFOLIO_DESIGN v0.2 mergad (PR #21). P1–P4, P6 mergade (PR #22–#26). Första portföljpilot (16 aktier, 10k, 1 %): 9 affärer, −33,23 USD, slut-equity 9 651 SEK, DD 4,02 %, inga portföljavslag. P5 mergad (PR #27). ORB-portföljpilot: 4 affärer, −12,11 USD, 6 `reservation_exceeded`; MRNA 2026-09-21 `zero_shares` = D-016 (dagsplan 11,86 USD/aktie mot ORB 4,90). D-018 mergad (PR #28); båda piloterna omkörda utan ändring (daily 9 affärer −33,23 USD; ORB 4 affärer −12,11 USD; `days_prevented=0`). UNIVERSE_DESIGN v0.1 mergad (PR #29). U0 mergad (PR #30): `data/snapshots.py` + `scripts/snapshot_listings.py`, D-019; första riktiga körning 2026-11-01 komplett (5 616 + 7 670 Nasdaq-rader, 33 567 Alpaca-assets). **Gren `feat/u1a-universe-model`** (ej mergad när U1B skrevs): U1 steg A – `data/universe_model.py`, `backtesting/universe.py`, D-024 fastställer D-020–D-023; 22 tester (333). **Gren `feat/u1b-universe-engine`** (ovanpå U1A): `run_portfolio(..., universe=, instrument_ids=)`, default `PilotUniverse` bitidentiskt; `not_in_universe` (T−1-medlemskap, key ARMED); händelser i öppna positioner observeras, avnotering → `valid_for_evaluation=False` + banner; `universe_audit`/rapportsektion `universe`/`config.json`; `--universe`/`--universe-mode` i CLI; serienyckel → `instrument_id` via ägare på sista stapeldatum, tvetydighet stoppar; `report_version 2`, `PORTFOLIO_VERSION 4`; 16 tester (349). Ingen leverantör, ingen avnoteringsexekvering.

## Senaste beslut
D-012 acceptanskriterier (§12 oförändrad; pilotresultat = funktionstest), D-013 fyllningspolicy (§4.1, `shares_reduced_at_fill` kontrafaktiskt), D-014 dedupe (key förbrukas permanent, ingen tidsåteraktivering). D-010 fortfarande föreslagen.

## Pågående uppgift
3C-2a mergad (main `1a2739e`, 450 tester; verklig körning: 20 serier, 47 161 rader, 40 945 `unowned_bars` = 86,8 %, 10 `provider_first_bar`, 9 `left_censored`, 1 `identity_unresolved`). **Beslut: `apply_bar_evidence` uppskjutet** – symbolkontinuitet hos Alpaca är ingen instrumentidentitet; ägarlösa staplar beror på att modellens spann börjar 2025-11-20. **Gren `feat/u2b-free-3c-2b-classify`**: read-only klassificering i `bar_evidence.py` (`classify_series`/`classification_report`/`run_classification`; klasser `conflict_other_owner`, `contradicted_owner`, `in_ticker_change_bound`, `gap_between_listings`, `after_listing_end`, `before_first_listing`, `unclassified` med dokumenterad prioritet och `sum_check`; identitetstäckning, hinkar, `reuse_check_coverage` inkl. rader 2B-filtret dolde, aktivitet på ägda datum), `--classify` i `scripts/bar_evidence_report.py`; 17 tester (467). Kör lokalt: `uv run python scripts/bar_evidence_report.py --classify --universe massive-recon-<version> --inventory massive-<v1> --inventory massive-<v2>` och dela bara aggregatet (väntat: nästan allt `before_first_listing`, `conflict_other_owner` 0 eftersom återanvändningsspärren går före). Nästa: beslut om oberoende identitetsevidens (fler Massive-snapshots bakåt / Alpaca `asof` / SEC EDGAR som motbevis) och om 2B ska spara uteslutna tickers lokalt; därefter första forskningskörning på `massive-recon-…-sparse` i research-läge (ogiltig för utvärdering per design).

## Nästa steg
1. Portföljmotor P1–P8 enligt PORTFOLIO_DESIGN §13 → funktionstest på piloten efter P6 → point-in-time-universum (Q-002) före någon tolkning enligt D-012. Varje steg egen PR med STEP3_DESIGN §11-tester.
2. Minutdata: öppna verifieringspunkter (historikstart, rate limit, SIVB, dubbelhämtning för sena korrigeringar) före 3e (ORB).
3. Point-in-time-universum (Q-002) blockerar fortfarande tolkning enligt D-012; Q-009, MSFT 2020-03-18, D-010 olösta.

## Öppna frågor
Q-001–Q-010 i `DECISIONS.md`. P-001–P-011 i `STRATEGY_SPEC.md` §13. Testmatris i `RISK_MODEL.md` §3.

## Filer att bifoga i nästa chatt
- Alltid: denna fil.
- Riskgranskning: `RISK_MODEL.md`.
- Fas 1: `DECISIONS.md`.
- Datapilot: `DATA_PILOT.md` och utdata från lokala körningar.
- Scanner: `SCANNER.md`, `STRATEGY_SPEC.md` §2–4.
- Portföljmotor: `PORTFOLIO_DESIGN.md`, `RISK_MODEL.md` §2–3, `STRATEGY_SPEC.md` §6.1/§11.
