# UNIVERSE_DESIGN – point-in-time-aktieuniversum (P8-förstudie)

**Version:** 0.1 (förstudie, 2026-11-01). Ingen implementation. Underlag: `STRATEGY_SPEC.md` §1, `PORTFOLIO_DESIGN.md` §11 och P8, `DATA_PILOT.md` §6–7 (det finns ingen `DATA_POLICY.md` i repot; användningsvillkoren står i `DATA_PILOT.md` §7), `DECISIONS.md` Q-002/D-011, datalagret (`data/`), scannern (`scanner/`) och portföljmotorn (`backtesting/`). Taggar: `[V]` verifierat mot leverantörens egen dokumentation under förstudien (datum anges), `[U]` uppgift från tredje part eller ej verifierad, `[D]` designval att fastställa.

Grundregel från spec §1: *universumet för dag T består av bolag som var noterade dag T−1, inklusive senare avnoterade; listor med endast nu noterade bolag får inte användas.* D-012: utan detta är varje resultat ett funktionstest.

## 0. Två nivåer – och varför de inte får blandas ihop

| | **Forskningsuniversum** (billigt, för att driva pipelinen) | **Utvärderingsuniversum** (för resultat enligt D-012) |
|---|---|---|
| Syfte | köra scanner/portfölj på hundratals tickers, hitta buggar, mäta `too_small`/`cost_to_risk`-andelar | skatta EV, PF, drawdown; walk-forward; §12-kriterierna |
| Krav | många tickers, avnoterade *får* saknas men ska räknas | varje handelsdag: komplett lista över noterade stamaktier med start/slut, inklusive konkurs/uppköp, utan framtidsinformation |
| Källa | Massive/Polygon `All Tickers` med `date` + Alpaca SIP-priser, eller EODHD | Norgate Platinum **eller** Sharadar, verifierat med stickprov mot SEC-källor (§8) |
| Rubrik i rapport | "funktionstest, ej evidens" (som i dag) | "point-in-time, universum vX, täckning Y %" – först efter kvalitetstesterna i §8 |

Ingen källa i §5 beskrivs som point-in-time-komplett förrän §8:s tester körts på den; det är en egenskap vi mäter, inte en etikett vi läser.

## 1. Fyra lager som hålls isär

| Lager | Fråga | Avgörs av | Information känd |
|---|---|---|---|
| **L1 Noterad** | fanns instrumentet på NYSE/Nasdaq/NYSE American dag T−1? | noteringsregister (start/slut per instrument) | T−1 |
| **L2 Handlingsbar** | gick det att köpa/sälja normalt? (inte handelsstoppad, inte sista dag före avnotering, inte under 1 USD-pennystock-regel om vi vill) | prisdata (fanns stapel, volym > 0), handelsstopplista om tillgänglig | T−1 |
| **L3 Pris-/volymfilter** | spec §1: `min_price`, median dollaromsättning 20 dagar ≥ `min_dollar_volume`, instrumenttyp = stamaktie | features (`dollar_volume_20d`, `close_prev`) + instrumenttyp från registret | T−1 |
| **L4 Signalfilter** | spec §2–4 (momentum, konsolidering, trigger) | scannern, oförändrad | T−1 |

L1–L3 är universumets ansvar (`Universe.members(T−1)` returnerar instrument som klarar L1 och L2; L3 beräknas av scannern men parametrarna ägs av spec §1). L4 ändras inte av detta arbete. Att skilja dem gör att rapporten kan visa *varför* en dag har N kandidater: hur många instrument var noterade, hur många handlingsbara, hur många klarade pris/volym, hur många gav signal.

## 2. Identifierare

- **`instrument_id`** (`[D]`): egen surrogatnyckel per *aktieklass* (share class), stabil över tickerbyten och namnbyten. Tickern är ett attribut med giltighetsintervall, aldrig nyckel.
- Koppling till externa id: `share_class_figi` (öppen standard, finns i Massive `[V]`), `cik` (SEC, bolagsnivå – inte aktieklass), `permaticker` (Sharadar, `[U]` ej verifierat i förstudien), `cusip` (licensbelagd; Alpaca accepterar den som filter men returnerar den inte `[V]`). Regel: `instrument_id` sätts av oss; varje extern id lagras i `identifier_map` med källa och datum.
- **Tickerbyten:** `ticker_history(instrument_id, ticker, valid_from, valid_to)`. Uppslag ticker→instrument sker alltid *med datum*; FB→META är samma instrument, två rader.
- **Återanvända tickers:** samma ticker kan tillhöra olika instrument i olika intervall (klassiskt problem). Kvalitetstest: inga överlappande intervall för samma ticker; prisserier lagras per `instrument_id`, inte per ticker. Alpaca-hämtning per `symbol` + `asof` (som SIVB-testet) måste därför styras av `ticker_history`.
- Dagens Parquet-lager är nycklat på ticker (`processed/daily/<source>/<TICKER>.parquet`). Migrering: ny katalog `processed/daily/<source>/by_instrument/<instrument_id>.parquet` med `ticker_history` som brygga; de 19 pilottickrarna får `instrument_id` via mapping – ingen omräkning av features behövs eftersom features är per serie.

## 3. Avnotering, uppköp, konkurs – vad som händer i kedjan

| Händelse | Prisdata | Universum | Motor (öppen position) |
|---|---|---|---|
| Konkurs/avregistrering | serien slutar; sista pris ofta efter brant fall | `listed_to` = sista handelsdag; ej medlem från dagen efter | position värderas till 0 från dagen efter sista stapel (RISK_MODEL §2.7, konservativt) och stängs `delisted_zero`; `[D]` variant: sista close |
| Kontantuppköp | serien slutar nära budpriset | som ovan | `[D]` stäng till sista close (`delisted_cash`) – 0 vore fel; kräver att vi kan skilja fallen (`delist_reason`) |
| Aktieuppköp/fusion | serien slutar; aktier byts | som ovan | `[D]` stäng till sista close, flagga `delisted_stock_merger` (vi modellerar inte innehav i förvärvaren) |
| Byte av lista (Nasdaq↔NYSE) | kontinuerlig | medlem hela tiden, `exchange` byter | inget |
| Till OTC | SIP-serie kan fortsätta | ej medlem (L1), position stängs `delisted_otc` till sista close på huvudlistan `[D]` |
| Tickerbyte | kontinuerlig per instrument | inget | inget (nycklat på `instrument_id`) |
| Split / omvänd split | as-traded-brott | inget | finns (3f `apply_split`, kontot `apply_split`) – kräver splitdata för **avnoterade** serier också (Yahoo saknar dem) |
| Spin-off | prisfall utan split | inget | `[D]` behandlas som utdelning i `adj_factor` (features), inte som split; öppen position: `[D]` ignorera spin-off-värdet (konservativt, underskattar P&L) |

`delist_reason` är därför ett obligatoriskt fält i utvärderingsuniversumet och "okänd" måste vara ett tillåtet värde som tvingar till den konservativa 0-värderingen.

## 4. Vad våra nuvarande källor kan och inte kan `[V]`

| | Kan | Kan inte |
|---|---|---|
| **Alpaca SIP (dagsdata, raw)** | as-traded OHLCV från 2016-01-04 (DATA_PILOT §6); avnoterade serier nås via `asof=` om vi *vet* tickern och datumet (SIVB verifierat); `GET /v1/corporate-actions` med typer för splittar, utdelningar, `cash_merger`, `stock_merger`, `spin_off`, `reorganization`, `worthless_removal`, `name_change` (dok. läst 2026-11-01) | ingen lista över historiskt noterade instrument (`/v2/assets` är nuläge); inga avnoterings- eller noteringsdatum; corporate actions-endpointens **tidigaste historik anges inte** i dokumentationen och måste mätas; inga symbolbyten som egen typ |
| **Alpaca minutdata** | per session för kända (ticker, dag) | samma som ovan; äldre dagar hela UTC-dygnet (hanterat) |
| **Yahoo** | splittar/utdelningar för *överlevande*; andra priskälla | avnoterade saknas eller omdöpta (SIVB 0 rader); ingen notering/avnoteringshistorik; retroaktiva ändringar |
| **Parquet-lagret** | append-only rådata, upsert per datum, `price_basis`, kvalitetsrapport per serie, `attach_splits` | nycklat på ticker; ingen plats för `listed_from/to`, `delist_reason`, tickerhistorik, identifierare; kandidattabeller per ticker utan universumtillhörighet per dag |

Slutsats: Alpaca kan vara **prisleverantör** även i utvärderingsuniversumet (plus corporate actions, om historiken räcker), men **medlemskapslistan måste komma från en annan källa**.

## 5. Datakällor – vad som faktiskt står hos leverantören

Priser lästa 2026-11-01 på leverantörens sidor om inget annat anges. Allt som rör *kvalitet* är `[U]` tills §8 körts.

| Källa | Avnoterade | Historik | Identifierare | Corporate actions | Kostnad | Kända begränsningar |
|---|---|---|---|---|---|---|
| **Norgate Data, US Platinum** `[V]` | ja, "delisted securities (select types)" tillbaka till 1990; historiska indexkonstituenter | till 1990 (Diamond: 1950) | egen; Windows-program + Python-paket, ingen webb-API | finns i produkten `[U]` (sidan nämner inte split/tickerbyten uttryckligen) | **630 USD/år** (346,50 USD/6 mån); Silver/Gold (270/360 USD/år) saknar avnoterade | kräver Windows-klient (vi kör CachyOS → VM eller Wine `[U]`); licens för personligt bruk; "select types" måste tolkas; exakt *noteringsdatum* kontra första prisdag ej verifierat |
| **Sharadar (via Nasdaq Data Link)** `[V]` delvis | "includes active and delisted tickers", >20 000 bolag | dagspriser sedan 1998 | `permaticker` `[U]` | `ACTIONS`-tabell `[U]` | **pris ej hittat** på de lästa sidorna; licens personlig/institutionell – måste hämtas från data.nasdaq.com | Nasdaq-ägd; API-nedladdning av hela tabeller; point-in-time-fält (`firstpricedate`, `lastpricedate`, `isdelisted`) `[U]` |
| **EODHD** `[V]` | `exchange-symbol-list/US?delisted=1`; "delisted tickers keep their full history up to the delisting date" | avnoterade före 2018: **endast EOD**; efter 2018: + fundamenta/splittar/utdelningar; efter 2021: + intradag | `Isin` (kan vara null), ingen FIGI | `symbol-change-history` (US) med datum; splittar bara för avnoterade efter 2018 | plan/pris ej angivet i artikeln (prissida ej läst) | **inga avnoteringsdatum i listan** (bara `General.IsDelisted` + `UpdatedAt` i fundamenta); täckning per ticker "kontakta support" |
| **Massive (f.d. Polygon)** `[V]` | `GET /v3/reference/tickers?date=…&active=false` ger tickers som fanns/avnoterats per datum; `delisted_utc` (kan saknas) | tickerlistor från **2003-09-10**; "effective-dated, not a copy saved on that day" – inte en äkta ögonblicksbild | `share_class_figi`, `composite_figi`, `cik` | `tickers/{id}/events` för namn-/symbolbyten | Stocks Basic 0 USD (2 års referenshistorik); referenshistorik "all history" från Starter; prisdata: Starter **29 USD/mån, 5 års historik** enligt tredjepartssida verifierad 2026-07 `[U]`; Developer 79 USD/10 år; Advanced 199 USD/20+ år | ingen nedladdningsbar security master; äldre poster saknar `type`/`primary_exchange` → filter tappar riktiga aktier; "effective-dated" betyder att dagens kunskap om gårdagen används – look-ahead-risk för *attribut*, inte för medlemskap |
| **Alpaca** `[V]` | se §4 | priser 2016– | symbol (+ `asof`), CUSIP som filter | ja (typer ovan), historikstart ej dokumenterad | ingår i paper-konto | ingen medlemskapslista |
| **Yahoo/Stooq** | nej/okänt | – | ticker | splittar (Yahoo) | gratis | inte för universum |
| **Tiingo** `[U]` | oklart; "supported tickers" med start/slutdatum nämns i community-kod, ej verifierat | "30+ års" prisdata enligt egen marknadsföring | ticker | okänt | ej läst | inte verifierat i förstudien |
| **CRSP (via WRDS)** `[U]` | akademisk guldstandard med `permno`, avnoteringsavkastning (`dlret`) | 1925– | permno/permco/cusip | fullständiga | institutionell licens; ej realistiskt för en privatperson | nämns bara som referens för vad "komplett" betyder |
| **Fria byggstenar** `[U]` | SEC EDGAR: `submissions`-API per CIK ger tidigare namn och nuvarande tickers; Form 25 (avnotering) och 8-K punkt 3.01 (notis om avnotering) är primärkällor för *datum och orsak*; Nasdaq Trader `nasdaqlisted.txt`/`otherlisted.txt` är dagliga nulägeslistor | EDGAR till 1990-talet; Nasdaq Trader bara nuläge | CIK | – | gratis | tung parsning; CIK är bolag, inte aktieklass; ingen historisk lista bakåt (men **vi kan börja arkivera Nasdaq Trader dagligen från nu** → äkta ögonblicksbilder framåt) |

Kostnadsfrågor att avgöra (`[D]`): (a) 630 USD/år Norgate mot Sharadar-pris (okänt) mot Massive Starter 348 USD/år + fortsatt Alpaca för priser; (b) om Windows-klient är acceptabel; (c) licensvillkor för att spara härledda tabeller i vårt Parquet-lager (DATA_PILOT §7 ska utökas per leverantör innan något lagras).

## 6. Survivorship och framtidsinformation – reglerna

1. **Medlemskap vid T−1.** `members(T−1)` = instrument med `listed_from ≤ T−1 < listed_to` och L2 uppfyllt T−1. Ingen uppgift från T eller senare används för att avgöra medlemskap.
2. **Noteringsdatum ≠ första prisdag.** Första stapeln i prisleverantörens serie får användas som `listed_from` *bara* om registret saknar datum, och då flaggas `listed_from_source = "first_bar"`. Spec §2 kräver dessutom ≥ 50 staplar för SMA50, så nya noteringar är automatiskt uteslutna tills historiken finns – det är en egenskap hos features, inte hos universumet.
3. **Effective-dated register** (Massive) ger attribut som de ser ut *i dag* för ett historiskt datum: `type`, `primary_exchange`, namn. Medlemskap (fanns/fanns inte) är tillförlitligare än attribut. Regel: attribut som används för filtrering (stamaktie, börs) tas från registret men `[D]` instrumenttypen får bara utesluta när den är *känd*; okänd typ → behåll och räkna.
4. **Backfill-bias:** leverantörer lägger till historik för instrument i efterhand (t.ex. en avnoterad serie som dyker upp vid nästa hämtning). Varje universumsnapshot får `snapshot_id` och `fetched_at`; körningar anger vilket snapshot de använt; en omkörning med nyare snapshot är en ny körning.
5. **Ingen rensning på utfall:** instrument tas aldrig bort för att serien "ser konstig ut" (brant fall, låg volym) – det är precis de som bär survivorship-effekten. Kvalitets-FAIL (strukturfel) utesluter, WARN gör det inte (som i dag).
6. **Avnoterade i resultatet:** rapporten redovisar antal affärer i instrument som senare avnoterades och deras R-bidrag separat; ett universum där den siffran är 0 över 10 år är en varningsflagga, inte ett bra resultat.
7. **Tidsgräns för L3:** `dollar_volume_20d` och `close_prev` är redan T−1-features (FEATURE_VERSION 1.1); universumet lägger inga egna volymmått.

## 7. Minimal versionshanterad datamodell `[D]`

Parquet under `data/universe/<provider>/<snapshot_id>/`, append-only som övriga lager, plus `manifest.json` (provider, hämtningstid, radantal per tabell, licensnot, `universe_version`).

```
instruments        instrument_id, name_latest, share_class_figi?, cik?, security_type,
                   country, source, fetched_at
listings           instrument_id, exchange, listed_from, listed_to (null = aktiv),
                   listed_from_source (register|first_bar), delist_reason
                   (bankruptcy|cash_merger|stock_merger|otc|voluntary|unknown), source
ticker_history     instrument_id, ticker, valid_from, valid_to, source
corporate_actions  instrument_id, type (split|reverse_split|cash_dividend|spin_off|
                   cash_merger|stock_merger|name_change|symbol_change|worthless),
                   ex_date, announce_date?, record_date?, ratio?, cash?, source, fetched_at
identifier_map     instrument_id, id_type (figi|cik|cusip|permaticker|eodhd_code), id_value,
                   valid_from?, valid_to?, source
universe_days      (materialiserad, valfri) date, instrument_id, l1_listed, l2_tradable,
                   l3_price_volume, reason_excluded  – en rad per instrument och session
```

`universe_version` (sträng) följer med i `config.json`, `summary.json`, `Trade.versions` och `Rejection` precis som `spec_version` i dag. Reglerna för L2 (vad "handlingsbar" betyder: stapel finns och `volume > 0`; `[D]` minsta antal staplar före T) och L3-parametrarna (spec §1, ej låsta) dokumenteras i manifestet.

## 8. Kvalitetstester (måste vara gröna innan en källa får kallas utvärderingsuniversum)

**Strukturella (deterministiska, offline på snapshotet):**
1. Inga överlappande `ticker_history`-intervall per ticker; inga luckor i `listings` för samma instrument utan `delist_reason`.
2. Varje `listed_to` har en prisstapel ≤ `listed_to` och ingen stapel > `listed_to` + 5 sessioner på huvudlistan (annars är avnoteringsdatumet fel eller serien fortsätter OTC).
3. Varje `listed_from` ≤ första prisstapel + 5 sessioner (annars saknas prisdata i början → `listed_from_source` måste vara `first_bar` och instrumentet uteslutas tills 50 staplar finns).
4. Splittar i `corporate_actions` matchar prisbrott i as-traded-serien (återanvänd `quality.py`:s split-like-detektor) – inklusive för avnoterade serier.
5. `instrument_id` unik per `share_class_figi`/`permaticker`; ingen ticker pekar på två instrument samma dag.

**Täckning (stickprov mot primärkällor, dokumenteras i DATA_PILOT):**
6. 30 kända avnoteringar 2016–2026 (konkurser: SIVB, SBNY, FRC, BBBY, PRTY; kontantuppköp: TWTR, ATVI, SGEN, VMW; aktieuppköp: XLNX, MXIM; till OTC: minst 3) – finns de med rätt sista dag (±1 session) och rätt orsak? Resultat som andel.
7. 20 kända tickerbyten (FB→META, GOOG-klasser, SQ→XYZ, TWTR, BRK-B-formatet) – samma `instrument_id` före/efter.
8. 10 återanvända tickers (kräver lista; SEC/EDGAR-sök) – två instrument, inga överlapp.
9. Antal noterade stamaktier per år jämfört med offentlig statistik (World Bank/WFE-antal noterade bolag i USA `[U]`): avvikelse > 15 % → förklara.
10. Survivorship-mått: andel instrument i universumet 2016-01-04 som saknas 2026-10-31. Om < 15 % är listan sannolikt överlevarbaserad (branschvis omsättning är högre `[U]`).

**Look-ahead (syntetiska, som §8 i STEP3_DESIGN):**
11. Flytta en avnotering en dag framåt i snapshotet → `members(T−1)` ändras bara från det datumet; inga tidigare dagar.
12. Mutera attribut (typ/börs) för framtida datum → medlemskap före datumet oförändrat.

## 9. Anslutning till scanner och portfölj (inga regeländringar)

> **Status efter U1 steg B (2026-11-01):** punkterna nedan är den ursprungliga skissen. Det som faktiskt gäller står i §9.1; skillnaderna: `members()` returnerar `Membership` (inte bara en mängd), avnoteringar i öppna positioner **exekveras inte** (de observeras och gör körningen ogiltig för utvärdering), kandidattabellen har ännu inte `instrument_id` (mappningen görs i motorn), och rapportens L1–L4-räkning per dag är inte byggd.

### 9.1 Vad som gäller sedan U1 steg B
- **Signatur:** `run_portfolio(series, cands, params, *, universe=None, instrument_ids=None)`. Utan `universe` skapas `PilotUniverse(series-nycklar)` – varje serie medlem varje dag, `mode="pilot"`, `point_in_time=False`; alla pilotkörningar före U1B är bitidentiska (test).
- **Medlemskap känt senast T−1:** i `pre_open` för session T anropas `universe.members(asof)` en gång per session med `asof` = senast markerade session (T−1; dagen före första sessionen för session 1). Effektiv tid avgör (D-023); antalet fakta vars `observed_at` ligger efter `asof` summeras till `knowledge_gap_share` (och `max_` per session) i `result.universe_audit["membership"]`. L2-kontrollen (`has_bar(instrument_id, asof)`) får därmed bara fråga efter staplar ≤ T−1 – testet `test_l2_check_only_sees_sessions_before_t` registrerar varje fråga.
- **Avslag:** kandidatrad vars instrument inte är medlem → `Rejection(stage="universe", reason="not_in_universe")`, `record_no_fill` (keyn förblir ARMED; blir instrumentet medlem senare läggs ordern då). Kontrollen ligger **efter** registerbeslutet (så `key_consumed`/`position_open` rapporteras som förut) och **före** nivåer, prioritering och reservationer. Rapporten har en fjärde avslagshink `universe`.
- **Översättning ticker → instrument (krav 8) – *ersatt av D-025, se §9.2*:** `series`/`cands` är nycklade på datalagrets symbol (dagens ticker hos Alpaca/Yahoo). ~~Varje nyckel löses en gång per körning: `instrument_id = universe.instrument_for(symbol, sista stapeldatum i serien)`, dvs. det instrument som ägde tickern den dag serien slutar.~~ Sedan D-025 löses varje nyckel med `universe.identify_series(symbol, alla stapeldatum)` (§9.2). Två instrument som gör anspråk på symbolen den dagen → `AmbiguousTicker` (körningen stoppas); inget instrument → `UniverseError` med uppmaning att ge `instrument_ids={symbol: instrument_id}` explicit; två serier på samma instrument → fel. Därefter används bara `instrument_id`: ett tickerbyte mitt i serien påverkar inte medlemskapet (test `test_ticker_change_keeps_the_instrument_a_member`). Att serien *innehåller* en annan emittents historia (återanvänd ticker hos leverantören) fångas av `universe.quality()` = `UniverseModel.check_prices(only_given=True)`: > 5 staplar före första `listed_from` eller efter sista `listed_to` → FAIL → `valid_for_evaluation=False` med skäl `universe_quality_fail`.
- **Händelser i öppna positioner (D-021):** efter stängningsraden i fas `close` hämtas `universe.events_for_positions(T, T)` och de som rör instrument vi fortfarande håller loggas i `universe_audit["position_events"]` (datum, ticker, instrument, typ, D-020-kategori, värde, antal, mark) och som `events`-rad `universe_<typ>`. **Ingenting säljs eller skrivs ned.** En avnotering → `valid_for_evaluation=False` med `unresolved_delisting` (kategori okänd/saknas) eller `delisting_not_executed` (verifierad kategori, exekvering saknas till U3). Corporate actions (`split` …) observeras bara; motorn drivs som förut av seriens `split_ratio` (test: split med matchande händelse är bitidentisk med split utan universum).
- **Rapport (report_version 2):** sektion `universe` (version, källa, läge, checksumma, point_in_time, sessions_checked, kunskapsgap, `excluded_uncertain`, `l2_checked`, `not_in_universe`, kvalitetsstatus + issues, `position_events`, `valid_for_evaluation`, `invalid_reasons`); `performance.valid_for_evaluation`/`invalid_reasons`; kolumn `valid_for_evaluation` på varje rad i `equity_curve`. `render_text` skriver vid ogiltig körning en banner **EJ GILTIG FÖR PRESTANDAUTVÄRDERING** och utelämnar equity-, P&L-, affärsstatistik- och drawdown-raderna; avslag, utnyttjande och universumraden skrivs alltid. `config.json` får `universe` (version, källa, läge, checksumma, point_in_time, instrument_map) och ingår i `config_hash`; `summary.versions.universe_version`. `Trade`- och `Rejection`-formaten är oförändrade (ingen ny kolumn i `trades.parquet`); `PORTFOLIO_VERSION = "4"`.
- **CLI:** `--universe pilot` (default, `PilotUniverse`, version `pilot-<n>`) eller `--universe <version>` som läser `data/universe/<version>/` (`UniverseModel.read`), `--universe-mode evaluation|research`.
- **Inte gjort:** ingen avnoteringsexekvering, inga `delisted_*`-exits, ingen `universe_days`-materialisering, ingen leverantörsladdare, inga ändringar i scanner/ORB/risk.

- `backtesting/universe.py`: `class Universe(Protocol): members(asof: date) -> set[instrument_id]`, `ticker_on(instrument_id, asof) -> str`, `delist_info(instrument_id) -> (listed_to, reason)`, `version`. `PilotUniverse(tickers)` (konstant, `version="pilot-19"`), `PointInTimeUniverse(snapshot_dir)`.
- **Scanner:** körs per instrument-serie som i dag (`compute_features` → `apply_rules`); ingen regel ändras. Nytt: kandidattabellen får `instrument_id` och `universe_version`; `is_candidate` förblir L4. L3 (pris/volym) beräknas redan av features; universumet läser `dollar_volume_20d`/`close_prev` i `members()` eller lämnar det till `apply_rules` (`[D]` – i dag är likviditetsregeln en av de 9 aktiva reglerna, så enklast är att L3 stannar i scannern och universumet bara hanterar L1–L2).
- **Portföljmotor:** `run_portfolio(series, cands, params, universe=...)`: i `pre_open` filtreras kandidatrader på `instrument_id ∈ universe.members(T−1)`; rader utanför loggas `not_in_universe` (nytt avslag, steg `universe`). Öppna positioner vars instrument lämnar universumet (`listed_to` passerad) stängs i `open`-fasen enligt §3 med nya exitorsaker (`delisted_zero`/`delisted_cash`/`delisted_stock_merger`/`delisted_otc`) – detta är P8:s enda ändring i exits och gäller bara händelser som i dag inte kan inträffa (pilotdatan har inga avnoteringar).
- **Rapport:** `candidates`-sektionen får L1–L4-räkning per dag (medel), `universe_version`, täckningsmåtten från §8 punkt 6–10 och "affärer i senare avnoterade instrument".
- **Ingen ny scannerlogik, inga nya trösklar:** `min_price`/`min_dollar_volume` är spec §1:s befintliga parametrar; om de är olåsta i `Thresholds` förblir de det.

### 9.2 Serieidentitet före featureberäkning (D-025, 2026-11-15)
- **Problemet med "ägare på sista stapeldatum":** regeln säger vem serien tillhör i slutet, inte vilkas staplar den innehåller. En leverantörsserie på en återanvänd ticker hade fått gamla bolagets OHLCV in i nya bolagets SMA, ADR, prior move, nivåer och kandidater – innan motorns `check_prices` hann flagga något.
- **Kontrakt:** `UniverseModel.identify_series(symbol, dates, instrument_id=None) -> SeriesIdentity`. Utan `instrument_id`: varje datum löses via tickerintervallen (`owners_of`), alla ägda datum måste ge samma instrument → `method="date_resolved"`. Med `instrument_id`: inget datum får ägas av ett annat instrument → `method="instrument_id"`. Oägda datum tillåts och räknas (`unowned_dates`; `check_prices` bedömer dem). Fel: `MixedSeriesError` (två ägare över serien), `AmbiguousOwnerError` (två ägare samma dag; i motorn `AmbiguousTicker`), `UnresolvedSeriesError` (ingen ägare / okänt id / tom serie). Aldrig ett val.
- **Var kontraktet tillämpas:** `scanner.pipeline.build_features(..., universe_model=None, instrument_id=None)` identifierar serien **före** `compute_features`; vid fel skrivs ingen feature- eller kandidattabell. `scripts/build_features.py --universe <version>`. `run_portfolio` använder `Universe.identify_series` (samma funktion via `PointInTimeUniverse`) i stället för sista-datum-regeln; `instrument_ids` verifieras nu i stället för att tas för givna.
- **Kompatibilitetsväg (pilot):** utan modell → `pilot_identity`: symbol = id, `method="pilot"`, not "unverified". Featuretabeller och portföljresultat är oförändrade (tester `test_build_features_records_identity_and_pilot_path_is_unchanged`, `test_engine_accepts_ticker_change_and_records_identity` + alla tidigare pilotregressioner).
- **Spårbarhet:** `identity` i features-/kandidat-`.meta.json`, `universe_audit["identity"]`, rapportens `universe.identity` och `universe.identity_methods`.
- **Kvar till U2:** när ett historiskt register finns bör importerade serier lagras per `instrument_id` (då är `date_resolved` en kontroll, inte identifieringen); `instrument_id`-kolumn i kandidattabellen; tolerans för registerfel på `listed_from` (ligger i `check_prices`, 5 sessioner).

### 9.3 Massive-referenslistor som snapshotkälla (U2B-FREE-1, 2026-11-15)
Efter kravet **0 kr i datakostnader** (D-026) ersätts U2-planen i §10 av en gratisväg (`U2A_FREE_DATAKALLOR.md`). Första steget är en ny källa i U0:s append-only-arkiv, **inte** en `UniverseModel`-laddare:
- `data/snapshots.py::snapshot_massive_tickers(store, effective_date=…)` hämtar `GET /v3/reference/tickers?market=stocks&date=<effective_date>&active=true|false&limit=1000` (Massive Basic, 0 USD) och följer `next_url` tills sista sidan; varje sida sparas rå som `active_pNNNN.json`/`inactive_pNNNN.json` under `data/snapshots/massive_tickers/<UTC>/` med manifest (sha256 per sida, radantal, HTTP-datum, rate-limit-headrar, status) och `extra`: `label = "effective_dated_reconstructed"`, `effective_date`, `fetched_at`, `active_count`/`inactive_count`, sidor och fel per lista, `last_updated_utc_min/max` ur raderna, `slept_s`, `redacted_files`.
- **Tre tider, aldrig förväxlade (D-023):** `effective_date` = datumet listan avser; `fetched_at` = när vi hämtade; `last_updated_utc` = när Massive senast uppdaterade raden. Massives dokumentation säger att en lista för ett tidigare datum är "the record as Massive maintains it now" – därför etiketten *effective_dated_reconstructed*, aldrig "point-in-time". `active=false` betyder *inaktiv på effective_date*, inte "avnoterad senare".
- **Status:** `complete` bara när båda listorna nått en sida utan `next_url` och alla sidor parsats (`status: "OK"`, `results`-lista). Nätverksfel/403/timeout, ofullständig JSON, `status: "ERROR"` eller sidtaket (`MASSIVE_MAX_PAGES`) ger `incomplete` (sparade sidor behålls) eller `failed`.
- **Takt och nyckel:** högst ett anrop per `min_interval` (12 s = Basic-planens 5/min), via injicerbar `sleep`/`clock`; 429 hanteras av `default_http_get` med `Retry-After`. Nyckeln läses från `MASSIVE_API_KEY` (`.env`) och skickas enbart som `Authorization: Bearer`; alla URL:er rensas från `apiKey` innan de lagras eller anropas; skulle en svarskropp eka nyckeln (t.ex. i `next_url`) ersätts den med `REDACTED` och sidan listas i `extra.redacted_files` – den enda redigering av råbytes som förekommer.
- **Råfält bevaras** (ticker, name, cik, composite_figi, share_class_figi, type, primary_exchange, delisted_utc, last_updated_utc …); ingen tolkning, ingen mappning till `UniverseModel` (U2B-FREE-2). FIGI/CIK kan saknas eller delas; samma ticker kan finnas i både aktiva och inaktiva listan (återanvänd ticker) – det är precis vad D-025 senare ska skilja på.
- CLI: `scripts/snapshot_listings.py --sources massive --date YYYY-MM-DD [--massive-min-interval 12]`; körs manuellt per datum, inte av timern. Räckvidd på Basic: ~2 år bakåt; äldre datum ger tomma/ofullständiga listor och ska mätas, inte antas.
- Villkor: självbetjäningsplanerna är för individuellt bruk; om lokal lagring av referensdata för eget bruk uttryckligen tillåts är **inte verifierat** `[U]` – projektägaren läser Massives villkor före första riktiga körning (DATA_PILOT §7.2). Inga verkliga anrop har gjorts i U2B-FREE-1.

### 9.4 Inventering av Massive-observationer (U2B-FREE-2B, 2026-11-22) – ett mellanformat, inte en UniverseModel
Verklig data (U2B-FREE-2A, 2026-11-20): 36 938 poster, 11 995 sannolika vanliga US-aktier efter strikt filter, 1 138 av dem avnoterade inom tvåårsfönstret, 40,7 % utan `share_class_figi`, ett enda effective-dated snapshot. Slutsats: en `UniverseModel` kan inte byggas ärligt ur ett snapshot – `Listing.listed_from` och `TickerSpan.valid_from` skulle behöva hittas på. Därför:
- `data/universe_massive.py::load_snapshot(dir)` importerar bara `complete`-snapshots med etiketten `effective_dated_reconstructed`, räknar om sha256 per sida, kontrollerar sidantal (manifest = listor = filer) och radantal (per fil och per lista) **innan** en rad tolkas; annars `SnapshotImportError`.
- **Urval** (`exclusion_reason`): `type == CS` ∧ `locale == us` ∧ `primary_exchange ∈ {XNAS, XNYS, XASE, ARCX, BATS}`. Allt annat räknas per orsak (`type_ADRC`, `type_ETF`, `type_missing`, `exchange_missing`, `exchange_OTCM`, `locale_gb` …) i `ImportReport.excluded_by_reason`.
- **Identitet**: `share_class_figi` unik inom snapshotet → `FIGI-<id>` (`exact`); annars unik `composite_figi` → `CFIGI-<id>` (`derived`); annars surrogat `MSV-<ticker>-<active|inactive>-<effective_date>` (`uncertain`, bara inventering). FIGI som delas av flera urvalda rader → alla `uncertain` med flaggan `figi_shared` (tickerbyte eller leverantörsfel – avgörs inte här). CIK är aldrig id (flagga `no_cik` när den saknas).
- **Tickers**: samma symbol i aktiva och inaktiva listan = förväntad återanvändning (`ticker_reused`), två instrument hålls isär; samma symbol två gånger i aktiva listan = `ambiguous_ticker`, kvar i inventeringen men aldrig medlem.
- **Observation ≠ historik**: `InstrumentObservation` har inga startdatum alls – bara "på `effective_date` hörde ticker X till instrument I, aktiv/inaktiv". `to_universe_model` höjer `NotImplementedError`. Verifierade `TickerSpan`/`Listing` kräver en andra källa (U2B-FREE-3): ett andra `effective_date`, Alpacas första stapel (`listed_from_source = first_bar`) eller Massive `events`. Alternativ liten modelländring om det behövs senare: `Listing.listed_from: date | None` med `listed_from_source = "unknown"` – **inte** gjord.
- **Tider**: `observed_at` = manifestets `fetched_at` för varje rad; `last_updated_utc` bärs bara som fält; `point_in_time = False`.
- **Avnoteringar**: `delisted_date` + `delisted_source = "massive:delisted_utc"`; inaktiv utan datum → `delisted_uncertainty = no_date`; datum efter `effective_date` → `after_effective_date` (artefakt); ingen orsak sätts (D-020-kategori förblir oavgjord).
- `observed_members(inv)` = aktiva, icke-tvetydiga instrument med `exact`/`derived` identitet – surrogat ingår inte. `MassiveInventory.write/read` under `data/universe_obs/<version>/` (append-only, version `massive-<effective_date>-<fetched_at>`), `ImportReport` i manifestet. CLI `scripts/build_universe_inventory.py` skriver bara aggregerade antal.

### 9.5 Tidslinjer ur flera snapshots (U2B-FREE-3A, 2026-11-22)
`data/universe_timeline.py` lägger observationer från flera `MassiveInventory` (olika `effective_date`) bredvid varandra utan att hitta på något om dagarna emellan:
- **Revisioner först:** `select_revisions` tar exakt en inventering per `effective_date` (`revision = latest | earliest`); övriga `observed_at` listas i `LinkReport.revisions_skipped`. Samma `effective_date` + samma `observed_at` = dubblett → fel. `revision_report(a, b)` mäter skillnaden mellan två hämtningar av samma datum (oförändrade, tillkomna, borttagna, ändrade per fält, identitetsbyten) – leverantörsrevisioner, inte marknadshändelser.
- **Länkning bara via FIGI-id** (`FIGI-…` exact, `CFIGI-…` derived). Surrogat (`MSV-…`) länkas aldrig (`surrogate_unlinked`). Tidslinjens `link_confidence` är aldrig högre än den svagaste observationen och sänks till `uncertain` vid `figi_shared` (uppgraderas aldrig), vid CIK som finns på båda sidor men skiljer (`cik_conflict`) eller vid skiljande `composite_figi` (`composite_figi_conflict`). Saknad identifierare är ingen konflikt. CIK skapar aldrig en länk.
- **`InstrumentTimeline`**: observationerna oförändrade och sorterade, `dates_observed`, `dates_not_observed` (snapshotdatum där id:t saknas – `not_observed`, aldrig `delisted`), `state_on(d)` ∈ {active, inactive, ambiguous, not_observed}, `TickerChangeBound(from, to, lo_exclusive=D1, hi_inclusive=D2)` för byten mellan två observationer med en ticker vardera (kluster ger `ticker_set_changed` i stället), `DelistingFact` (datum, källa `massive:delisted_utc`, `consistent` om sista aktiva ≤ datum ≤ första inaktiva observation, `inconsistent` annars eller vid `after_effective_date`, `unknown` utan datum), flaggor `reactivated`, `delisted_date_revised`, `attribute_changed`, `ticker_reused[_unverified]`. `observed_at` per observation = snapshotets `fetched_at`; `point_in_time = False`.
- **Återanvända tickers** över tidslinjer slås aldrig ihop; verifierad återanvändning kräver att den tidigare ägaren syns inaktiv senast när den nya är aktiv, annars `ticker_reused_unverified`.
- Avvikelser mot designrapporten (`U2B_FREE_3_DESIGN.md`): CIK-/composite_figi-konflikt sänker konfidensen (säkerhetskrav 3A), `DelistingFact` ersätter designens tuple, `state_on` tillkom; `timeline_to_model` och U0-jämförelse är fortfarande inte byggda (3B/3C).

### 9.6 `UniverseModel` ur tidslinjer (U2B-FREE-3B-1, 2026-11-22)
`data/universe_build.py::timeline_to_model(timelines, link_report, ModelPolicy) -> (UniverseModel, BuildReport)`, enligt `U2B_FREE_3B_DESIGN.md` med korrigeringen om prefix-monotoni:
- **Policy** (`ModelPolicy`): `continuity = last_observation` (stegfunktion; standard) eller `observed_only` (endagsfakta, test-orakel); `confidence = (exact,)` (derived bara som uttrycklig opt-in); `listed_from = observed`; `max_gap_days = 95`; `allow_sparse = False`. Snapshots längre isär än tröskeln (eller ett enda snapshot) ⇒ `BuildError`, om inte `allow_sparse=True`; då får version suffix `-sparse`/`-single` och `notes`/`BuildReport.coverage` säger detsamma.
- **Karantän** (`quarantine_reasons`): flaggorna `figi_shared`, `cik_conflict`, `composite_figi_conflict`, `ambiguous_ticker`, `mixed_state_same_date`, `delisting_inconsistent`, `delisted_date_revised`, `reactivated`, `ticker_reused_unverified`, `attribute_changed`, `ticker_set_changed`, `surrogate_unlinked`, samt `confidence_<nivå>` utanför policyn, `delisting_unknown/inconsistent` och `ambiguous_state`. Karantän = utanför modellen, räknad per orsak och listad; inaktiva-enbart-tidslinjer räknas som `skipped_inactive_only` (ingen medlemskapsinformation).
- **Rader**: `Listing(listed_from = första observerade aktiva datum, listed_from_source = "observed")` – "noterad senast detta datum", aldrig första handelsdag; `listed_to` endast från `DelistingFact.consistency == consistent` med `Delisting(category = unknown, source = massive:delisted_utc)`; `TickerSpan` byter vid observationen som visar den nya tickern, `source = policy:last_observation;bound=(D1,D2]` – ingen dag inuti gränsen påstås; `Identifier` share_class_figi (`exact`) och cik (`derived`, bolagsnivå). `observed_at` per rad = `fetched_at` för den senaste observation raden bygger på; bygget vägrar observationer vars `observed_at` inte är snapshotets `fetched_at` eller inte ligger efter `effective_date`.
- **Spärrar**: versionsprefix `massive-recon-`, `notes` = JSON med etikett, policy, täckning, datum, `observed_at` och överhoppade revisioner; `UniverseModel.validate()` FAIL ⇒ `BuildError`; `PointInTimeUniverse.describe()` läser etiketten och rapporterar `point_in_time = False` + `label` (enda ändringen i `backtesting/universe.py`). Vägran av `evaluation`-läge och `universe_grade` i rapporten är 3B-2.
- **Kunskapstid – begränsning redovisad i stället för kringgången:** en modellrad som bundlar fakta från två hämtningar (listing öppnad vid D1, stängd av avnotering lärd vid D2) bär det senare `fetched_at`. `members(asof, knowledge_at)` på en fullständigt ombyggd modell kan därför bara *under*-rapportera vad som var känt tidigare, aldrig läcka senare fakta; det ärliga objektet för "vad visste vi vid F1" är modellen byggd på F1-prefixet. `compare_models(a, b, dates)` gör skillnaden mellan prefixbygge och full ombyggnad synlig (per datum: tillagda/borttagna, instrument bara i a/b). `knowledge_at` gör aldrig modellen till PIT: `knowledge_gap` förblir 100 % för alla asof före hämtningen.
- `BuildReport`: policy, datum, `observed_at`, överhoppade revisioner, största gap, täckning, inkluderade, karantän per orsak och id, `skipped_inactive_only`, listings (stängda av avnotering, öppna förbi sista observation), spans, materialiserade byten, avnoteringar, identifierare, validate-varningar.

### 9.7 Säkerhetsspärrar för rekonstruerade universum (U2B-FREE-3B-2, 2026-12-06)
- **Klassificering** (`backtesting/universe.py::classify_model`): `universe_grade = reconstructed` när byggets etikett finns i `notes` (JSON, `point_in_time: false` + `label`) **eller** versionen börjar med `massive-recon-` – ett märke räcker (`grade_basis = notes.label+version_prefix | notes.label | version_prefix`). Annars `pit` med `grade_basis = model_unlabelled`: det betyder bara att ingen markerat modellen som rekonstruerad; det är ett *anspråk från modellens källa* (register, handbyggd fixtur), aldrig bevis – `pit_verified` är alltid `False` eftersom ingen verifieringsmekanism finns. `PilotUniverse` ger `pilot`. `coverage` (dense/sparse/single) läses ur `notes` och blir `None` om noterna saknas – aldrig antaget `dense`.
- **Spärren** ligger på två ställen: (1) `PointInTimeUniverse.__init__` anropar `refuse_evaluation_if_reconstructed(grade, mode, version)` **före** `validate()` – en rekonstruerad modell kan inte konstrueras i `evaluation`-läge, oavsett `knowledge_at` (som bara är ett `members()`-argument); (2) `run_portfolio` anropar samma funktion på `universe.describe()` innan serier identifieras, så även en egen `Universe`-implementation som påstår `reconstructed` + `evaluation` stoppas vid motorns dörr. Felet pekar på `mode='research'`.
- **Gles täckning:** `describe()["coverage"] in (sparse, single)` ⇒ motorn lägger `universe_sparse_coverage` i `invalid_reasons` och sätter `valid_for_evaluation = False`. Körningen fullföljs (tekniskt lyckad forskningskörning; affärer, avslag och ledger skrivs), men rapporten visar bannern **EJ GILTIG FÖR PRESTANDAUTVÄRDERING** och inga prestandarader. En `dense` rekonstruerad modell ger ingen ogiltighetsorsak men förblir `reconstructed` (banner **REKONSTRUERAT UNIVERSUM** skrivs alltid för graden).
- **Metadata:** `describe()` och rapportens `universe`-sektion bär `universe_grade`, `grade_basis`, `pit_verified`, `coverage`, `label`; `config.json` bär `universe_grade` och `coverage` (ingår i `config_hash`); textraden "Universum:" skriver grade och coverage. `valid_for_evaluation`-arkitekturen är oförändrad – bara en ny orsak tillkom.
- Begränsning: `pit` säger inget om verklig point-in-time-täckning; den enda källan med sann `observed_at` är U0 framåt. `pit_verified` förblir `False` tills en kontroll mot U0-arkivet finns (3C).

## 10. Stegvis plan

| Steg | Innehåll | Kostnad | Resultat |
|---|---|---|---|
| U0 | Börja arkivera Nasdaq Trader-listorna dagligen (cron, append-only) och Alpaca `/v2/assets` | 0 | äkta ögonblicksbilder framåt från i dag |
| U1 | `universe.py` med `PilotUniverse`, datamodellen i §7 som tomma tabeller + strukturella tester 1–5 på syntetiska data; `not_in_universe` och `delisted_*` i motorn (syntetiskt testade) | 0 | kod klar för vilken källa som helst |
| U2 | **Forskningsuniversum:** Massive Basic (0 USD) – `All Tickers?date=` för 2016-01-04 och kvartalsvis framåt (2 års referenshistorik på Basic räcker inte; verifiera om `date` bakåt kräver Starter) → lista över ~5 000 stamaktier per kvartal; priser från Alpaca per `ticker_history` + `asof`; Alpaca corporate actions för splittar. Mät täckning (§8 6–10) | 0–29 USD/mån | pipelinen körs på hela marknaden; `too_small`-andelen vid 10 000 SEK blir känd på riktigt |
| U3 | Beslut om utvärderingskälla efter U2:s mätningar: Norgate Platinum (630 USD/år, Windows) eller Sharadar (pris att hämta) | 630 USD/år eller Sharadar-pris | – |
| U4 | **Utvärderingsuniversum:** ladda källan till §7-tabellerna, kör §8 helt, dokumentera i DATA_PILOT, uppdatera DATA_PILOT §7 med licensen | ingår | första körning som får kallas point-in-time – med täckningssiffrorna i rubriken |
| U5 | Jämför U2 och U4 på samma period: antal affärer, EV, andel avnoterade – skillnaden *är* survivorship-effekten i vår pipeline | – | kvantifierad bias |

Beslut att fatta före U1 (`[D]`): avnoteringsvärdering per orsak (§3), spin-off-hantering, L2-definition, om L3 stannar i scannern, `instrument_id`-källa (egen surrogat + FIGI). Dessa förs in som D-019– när de tas. Q-002 i DECISIONS uppdateras med hänvisning hit.

## 11. Status och beslut efter U0 (2026-11-01)

### 11.1 U1 steg A (2026-11-01) – datamodell och kvalitetstester
D-020–D-023 fastställda genom **D-024** med begränsningar (olösta avnoteringar aldrig i equity-kurvan; U0 2026 ≠ PIT 2016; modellen värderar inte; `uncertain` ute ur utvärdering; L2 = stapel med volym).

Implementerat (ingen leverantörsintegration, inga regel- eller riskändringar, ingen exekvering i portföljmotorn):
- `data/universe_model.py`: frusna radtyper `Instrument`, `Listing` (slutet intervall `listed_from ≤ d ≤ listed_to`, `listed_to` = sista handelsdag), `TickerSpan` (halvöppet `[valid_from, valid_to)`), `Identifier` (`match_confidence`), `Delisting` (D-020-kategori + `replacement_value_per_share`), `CorporateAction`; alla med `source` och `observed_at` (kunskapstid, UTC). `UniverseModel.validate()` → FAIL vid överlappande noteringar, överlappande/tomma tickerintervall (även vid återanvänd ticker), okänt `instrument_id`, ogiltiga enum-värden, `verified_replacement` utan värde; WARN vid `listed_to` utan avnoteringshändelse och omvänt. `check_prices(bar_dates)` → FAIL vid staplar efter `listed_to` (tolerans 5 sessioner) eller inga staplar i en stängd notering; WARN vid sen första stapel mot registerdatum. Parquet + manifest under `data/universe/<version>/`, versioner oföränderliga.
- `backtesting/universe.py`: `Universe`-protokoll med `members(asof, knowledge_at=None)` → `Membership(members, excluded_uncertain, knowledge_gap, facts_total, source)`, `instrument_for(ticker, asof)` / `ticker_on(instrument_id, asof)` (datumstyrda, `AmbiguousTicker` vid dubbelträff), och separat `events_for_positions(start, end)` (avnoteringar + corporate actions oavsett medlemskap, D-021). `PointInTimeUniverse(model, has_bar=None, mode=evaluation|research)` vägrar modeller med FAIL. `PilotUniverse(tickers)` för dagens 19 överlevare: alla medlemmar alla dagar, `knowledge_gap = None`, källa `pilot_list` – uttryckligen inte point-in-time.
- `from_u0_snapshot` höjer `NotImplementedError` med motivering: U0 beskriver hämtningsdagen, inte det förflutna (D-024 p. 2).
- `tests/test_universe.py` (22): intervallgränser (inklusive/halvöppet), överlapp, återanvänd ticker (gap, byte, tvetydighet), observationstid kontra effektiv tid (`knowledge_gap`, `knowledge_at`), avnotering kontra medlemskap, saknade/överskjutande priser, Parquet-rundtur, pilot-wrapper.

Avvikelser mot §7-skissen: `ticker_history` heter `ticker_spans`; `delist_reason` ersatt av tabellen `delistings` (D-020-kategori per händelse); `fetched_at` heter `observed_at` genomgående (D-023); `universe_days` ej materialiserad ännu. Motorn tar fortfarande inte emot ett `Universe` – det är U1 steg B/U3.

Öppet efter steg A: minsta antal staplar före T för L2; spin-off i `adj_factor`; var `universe_version` skrivs i `config.json`/`Trade.versions` (steg B); vilket historiskt register som fyller modellen (U2, Massive/Norgate – inget valt).

### 11.2 U1 steg B (2026-11-01) – Universe i portföljmotorn
Implementerat enligt §9.1. 16 nya tester i `tests/test_portfolio_universe.py` (349 totalt): pilotregression (default = `PilotUniverse`, bitidentiskt; icke-bindande PIT-universum = pilot), `not_in_universe` utan keyförbrukning och med senare inträde, `uncertain` i evaluation/research, upplösning av serienyckel (gammal död emittent med samma ticker, återanvänd ticker med främmande historia → kvalitets-FAIL, tvetydig/olöslig nyckel → fel, explicit `instrument_ids`), tickerbyte, `observed_at` efter simulerad dag (kunskapsgap 100 % mot 0 % med identiskt utfall), olöst/verifierad avnotering i öppen position (ogiltig körning, banner, ingen försäljning), avnotering efter exit (opåverkad), split med matchande händelse, L2 läser aldrig dag T, config/summary-identitet, CLI med lagrad modell. Öppet: om upplösningsregeln "ägare på sista stapeldatum" ska fastställas som beslut (förslag D-025) eller ersättas av `instrument_id` i kandidattabellen när en leverantör finns; L2 minsta antal staplar; `delisted_*`-exits (U3).

### 11.3 D-025 (2026-11-15) – serieidentitet före featureberäkning
Beslutat och implementerat enligt §9.2: `identify_series`/`owners_of`/`SeriesIdentity` i `data/universe_model.py`, `Universe.identify_series` i `backtesting/universe.py` (pilot = kompatibilitetsväg), `build_features` identifierar före beräkning, `run_portfolio` använder samma kontrakt, `--universe` i `scripts/build_features.py`. 9 tester i `tests/test_identity.py` (358 totalt): återanvänd ticker över två ägare (modell, `build_features`, motor), tickerbyte med oägt prefix, överlappande intervall → tvetydighet, oupplöst/okänt id, pilotväg oförändrad. Öppet som i §9.2 sista punkten.

### 11.4 U2B-FREE-1 (2026-11-15) – Massive-snapshots
Implementerat enligt §9.3; 15 offlinetester i `tests/test_snapshots_massive.py` (373 totalt): komplett hämtning över flera sidor, aktiva + inaktiva, saknade FIGI/CIK, återanvänd ticker, takt (`min_interval`), 429 med `Retry-After`, 403/timeout/avbruten paginering/`status: ERROR`/sidtak → aldrig `complete`, nyckel aldrig på disk eller i utskrift (inkl. ekad `next_url`), saknad nyckel → `failed` före nätverk, append-only, U0-källorna oförändrade, `data/**` git-ignorerat, CLI. Öppet: Massives villkor för lokal lagring; verklig Basic-åtkomst (räckvidd, faktiska rate-limit-headrar) kontrolleras separat.

### 11.5 U2B-FREE-2B (2026-11-22) – inventering i stället för UniverseModel
Implementerat enligt §9.4; 11 offlinetester i `tests/test_universe_massive.py` (384 totalt): verifierad laddning, manipulerad sida, ofullständigt/fel källa, sid- och radantal, strikt urval med alla orsaker, identitet (exact/derived/surrogat/delad FIGI), återanvänd och tvetydig ticker, `observed_at = fetched_at` och inga startdatum, avnoteringsdatum med källa/osäkerhet utan orsak, Parquet-rundtur, CLI. Begränsning: ingen `UniverseModel`, ingen motorkoppling. Nästa (U2B-FREE-3): andra källa för startdatum och §8-jämförelse mot U0 samma dag.

### 11.6 U2B-FREE-3A (2026-11-22) – länkade observationer
Implementerat enligt §9.5; 11 offlinetester i `tests/test_universe_timeline.py` (395 totalt): unik FIGI två datum, FIGI med motstridig CIK/composite_figi, surrogat olänkade, delad FIGI förblir osäker, tickerbyte som gräns `(D1, D2]`, återanvänd ticker (verifierad/overifierad), aktiv→inaktiv konsistent inkl. gränsvärden, återaktivering/motstridiga datum/okänt/artefakt, saknad i senare snapshot = `not_observed`, två revisioner samma datum + `revision_report`, sortering/determinism/tidsstämplar. Kvar: 3B `timeline_to_model` med deklarerad policy (`listed_from_source="observed"`, `continuity="last_observation"`), 3C U0-jämförelse; riktig data kräver ett andra Massive-snapshot (ägarens beslut, 0 kr).

### 11.7 Hotfix U2B-FREE-3A (2026-11-22) – blandat tillstånd samma datum
Första körningen på två verkliga inventeringar (2025-11-20, 2026-11-20) kraschade i `_delisting`: ett delat FIGI-kluster hade en aktiv och en inaktiv rad på **samma** `effective_date`; per-datum-tillståndet blev tvetydigt (`None`), `first_inactive` blev `None` trots att `delisted_date` fanns → `TypeError`. Rättning: gränserna tas från observationerna själva (en blandad dag *har* en inaktiv rad), en blandad dag flaggas `mixed_state_same_date` och ger `DelistingFact.consistency = unknown` med not – den jämförs aldrig och löses inte. Inga avnoteringsdatum hittas på, utebliven observation tolkas fortfarande inte som avnotering. Regressionstester: blandad dag ensam, aktiv→blandad (det verkliga fallet), blandad→inaktiv, blandad utan datum, samt oförändrade bedömningar för rena fall (397 tester).

### 11.8 U2B-FREE-3B-1 (2026-11-22) – modell ur tidslinjer
Implementerat enligt §9.6; 10 offlinetester i `tests/test_universe_build.py` (407 totalt): exact-tidslinje → listing/spans/identifierare med källkoder, karantän för varje flagga och konfidens, verkliga flaggor via `link_inventories`, konsistent avnotering (kategori `unknown`, `observed_at` = senare hämtning), tickerbyte materialiserat vid observationen (inget datum inuti gränsen), gles/singel täckning vägras resp. märks, `observed_only`-orakel kontra stegpolicy (inkl. `listings_open_past_last_observation`), `observed_at` ⊆ `fetched_at` och vägran av manipulerade observationer, prefixmodell oförändrad + synliga revisioner vid full ombyggnad + ingen framtidsinformation vid `knowledge_at` + kunskapsgap 100 %, determinism och vägran av PIT-anspråk. Kvar: 3B-2 (`universe_grade`, vägran av `evaluation`-läge, `universe_sparse_coverage`), 3C (U0-jämförelse, `listed_from = first_bar`).

### 11.9 U2B-FREE-3B-2 (2026-12-06) – spärrar
Implementerat enligt §9.7; 7 offlinetester i `tests/test_universe_guards.py` (414 totalt): rekonstruerad + evaluation vägras (även default-läge), research fungerar; spärren håller på etikett eller versionsprefix var för sig och nås inte via `knowledge_at`; motorns dörr stoppar en egen `Universe` som påstår reconstructed+evaluation; pilot och omärkta modeller graderas utan PIT-bevis och legacy-flöden är bitidentiska; gles rekonstruerad forskningskörning fullföljs men är ogiltig (`universe_sparse_coverage`) i audit, summary, equity_curve, textrapport och config; dense rekonstruerad får ingen ogiltighetsorsak; sparse-metadata överlever Parquet/manifest-rundtur. Verklig data (3B-1): 3 853 inkluderade, 10 367 karantänsatta, gap 365 dagar ⇒ `-sparse`.

### 11.10 Läge efter U0

U0 implementerat: `data/snapshots.py` + `scripts/snapshot_listings.py` (D-019). Öppna beslut inför U1, formulerade som förslag i `DECISIONS.md`: **D-020** avnoteringsvärdering i fem kategorier där okänt utfall aldrig tyst påverkar huvudresultatet (`unresolved_delisting`), **D-021** T−1-medlemskap för nya köp skilt från corporate actions i befintliga positioner, **D-022** `instrument_id`/tickerintervall/`match_confidence`, **D-023** effektiv tid kontra kunskapstid (`observed_at`). §3:s tabell ska läsas med D-020: "värde 0" gäller bara kategori 4 (verifierat värdelös); allt osäkert går till den olösta gruppen. Kvarstående val före U1-kod: L2-definition (stapel + volym > 0; minsta antal staplar?), om L3 stannar i scannern, spin-off-hantering i `adj_factor`.

## Versionshistorik
- 0.9 (2026-12-06): U2B-FREE-3B-2 – §9.7 universe_grade, evaluation-spärr, universe_sparse_coverage, §11.9.
- 0.8 (2026-11-22): U2B-FREE-3B-1 – §9.6 modell ur tidslinjer under explicit policy, §11.8; `listed_from_source = observed`.
- 0.7 (2026-11-22): U2B-FREE-3A – §9.5 tidslinjer ur flera snapshots, §11.6.
- 0.6 (2026-11-22): U2B-FREE-2B – §9.4 inventering av observationer (mellanformat), §11.5.
- 0.5 (2026-11-15): U2B-FREE-1 – §9.3 Massive-snapshots som effective_dated_reconstructed, §11.4; §10 U2-raden ersatt av gratisvägen (D-026).
- 0.4 (2026-11-15): D-025 – §9.2 serieidentitet före featureberäkning, §9.1 sista-datum-regeln struken, §11.3.
- 0.3 (2026-11-01): U1 steg B – §9.1 (vad som gäller i motorn), §11.2.
- 0.2 (2026-11-01): U1 steg A – §11.1, D-024 fastställer D-020–D-023; datamodell och `Universe` implementerade utan motorintegration.
- 0.1 (2026-11-01): förstudie efter P1–P6/ORB och D-018. Leverantörsuppgifter lästa från Norgate (paketsida), EODHD (artikel om avnoterade), Massive (All Tickers-dokumentation och kunskapsbas), Alpaca (corporate actions-referens), QuantRocket (Sharadar-sidor); Massive-priser via tredjepartssida. Inget verifierat mot faktisk data ännu.
