# F-001 – Forskningsprotokoll

**Version:** 1.0 (2026-12-13). **Status:** fastställt dokumentationsprotokoll; inför ingen kod, ändrar inga gränsvärden.
Grund: `STRATEGY_SPEC.md` §11–12, D-012, D-015, D-017, D-024, D-026, D-027, R-001, R-002/R-002B (`PORTFOLIO_DESIGN.md` §15), `UNIVERSE_DESIGN.md`.

Syfte: varje körning ska kunna svara på tre frågor *innan* resultatet läses – vilken klass den tillhör, vad den får användas till, och hur den identifieras. Protokollet skyddar mot att pilot- eller rekonstruerade resultat glider över i påståenden om historisk lönsamhet.

## 1. Tre körningsklasser

| Klass | Universum | Maskinläsbart | Får användas till | Får **inte** användas till |
|---|---|---|---|---|
| **A. Funktionstest** | pilotdata (`PilotUniverse` i `run_portfolio.py`, eller `run_trades.py`) | `universe_grade=pilot`, `valid_for_evaluation=false`, `invalid_reasons=["pilot_universe_not_point_in_time"]`, `pit_verified=false`, `point_in_time=false` (R-001 i `run_trades.py`, R-003 i portföljauditen) | verifiera scanner, signaler, risk, orderhantering, rapportering; felsökning; regressioner | påstå historisk lönsamhet eller statistiskt belagd edge; optimera på pilotresultat och kalla utfallet oberoende validering |
| **B. Diagnostisk forskning** | rekonstruerat universum (`massive-recon-…`, `mode="research"`) | `universe_grade=reconstructed`, `valid_for_evaluation=false`, `invalid_reasons` ⊇ `["universe_reconstructed"]` (D-027), `point_in_time=false`, `pit_verified=false` | datatäckning, identitetsosäkerhet, kunskapsgap, avslag; teknisk känslighet för *förhandsdefinierade* antaganden; simuleringsbeteende uttryckligen som diagnostik | godkänna historisk prestationsutvärdering; slutsatser om positiv edge ur P&L, EV, profit factor eller drawdown; välja "vinnande" parametrar på rekonstruerade resultat och presentera dem som oberoende validerade |
| **C. Historisk prestationsutvärdering** | PIT-universum inkl. avnoterade (spec §11.1) med uppfyllda grindar (§3.3 nedan) | `universe_grade=pit` **och** verifierade grindar; `pit_verified=false` betyder att PIT-korrekthet inte är verifierad | acceptanskriterierna i §5 | allt annat |

`universe_grade=pit` i metadata räcker inte för klass C: `classify_model` sätter graden för varje omärkt modell (`grade_basis=model_unlabelled`) och `pit_verified` är `False` för alla modeller som finns i dag. F-001 uppgraderar ingen befintlig datakälla till verifierad PIT; det kräver verifiering mot U0-arkivet framåt i tiden (D-019, D-024) och ett eget beslut.

## 2. Förhandsregistrering

Varje experiment registreras **före** första körning som en fil `docs/experiments/F-<nnn>.md` (git-spårad, utan instrumentidentifierare) med fälten nedan. Resultatavsnittet fylls i efteråt och får aldrig ändra förhandsavsnittet; ändringar i förhandsavsnittet efter första körning är en ny registrering med nytt ID.

```
# F-<nnn> – <titel>
Datum: <YYYY-MM-DD>            Klass: pilot | reconstructed research | evaluation
Forskningsfråga:               <en mening>
Hypotes (H0/H1):               <falsifierbar; H0 är "ingen skillnad"/"ingen edge">
Tillåtna data:                 källa(or), universumversion(er), period, entry-modell
Förhandsbestämda parametrar:   <låsta värden; inga intervall att söka i>
Jämförelsescenarier:           baseline | seeded_random (frön: …) | research_hypothesis | risktrappa (D-017-variant …)
Mått som får studeras:         <tekniska/statistiska mått per klass, se §1>
Tillåtna slutsatser:           <t.ex. "täckningsglapp per år", "avslagsorsaker per kategori">
Förbjudna slutsatser:          <t.ex. "edge", "bästa parameter", "förväntad avkastning">
Stoppkriterier:                <t.ex. inputs_verifiable=false, saknade sessioner > x %, universe_quality FAIL>
Saknade data:                  <hantering: avbryt | redovisa | kör delmängd – aldrig fyll i>
Beslut efter experimentet:     <vilket beslut (D-xxx) resultatet ska mata, och vad som händer vid varje utfall>
Referenser:                    STRATEGY_SPEC §…, DECISIONS D-…, PORTFOLIO_DESIGN §…

## Resultat (efterhand – ändrar inte något ovan)
Körningar:        run_id, universumversion, universe_grade, valid_for_evaluation, invalid_reasons
Identitet:        git_commit, git_dirty, config_hash_normalised, input_manifest_hash, experiment_fingerprint, inputs_verifiable
Observationer:    <bara mått som "Mått som får studeras" tillåter>
Avvikelser:       <allt som skilde sig från registreringen, inkl. körningar som kasserades och varför>
Beslut/nästa steg:<vad som faktiskt beslutades; hänvisning till D-xxx om nytt beslut>
```

Avvikelser från registreringen (ett extra scenario, en ändrad parameter) gör körningen **utforskande** (§6) – den rapporteras, men bevisar inget.

## 3. Reproducerbarhet och jämförbarhet (R-002/R-002B)

Varje körning bär i `config.json`/`summary.json` (portfölj) eller `summary.json` + `<run>.manifest.json` (pilot):

- `git_commit` – koden; `git_dirty=true` betyder att arbetskatalogen hade ospårade ändringar: **commit ensam identifierar då inte koden**, och körningen får bara redovisas som "ej reproducerbar från commit". `git_dirty=null` = okänd kodversion.
- `config_hash_normalised` – körkonfigurationen utan `run_id`, `data_dir` och git-fält.
- `input_manifest_hash` – kanoniskt sorterade indataposter (roll, relativ sökväg, SHA-256, storlek, status, session). Parquet-indata och universummodellens sju filer hashas från exakt de bytes som parsas.
- `experiment_fingerprint` – SHA-256 över (commit, `git_dirty`, normaliserad config-hash, manifest-hash).
- `inputs_verifiable` – `false` om någon fil ändrades under körningen, låg utanför datakatalogen eller om manifest saknas.
- universumversion, `universe_grade`, `coverage`, `point_in_time`, `pit_verified`, `valid_for_evaluation`, `invalid_reasons`.

Definitioner:

1. **Samma kod och konfiguration:** samma `git_commit`, `git_dirty=false` i båda, samma `config_hash_normalised`.
2. **Samma filbytes:** samma `input_manifest_hash` (och därmed samma poster per roll). Byteidentitet säger *inget* om datakvalitet eller historisk giltighet – två identiska körningar på ett rekonstruerat universum är lika ogiltiga för utvärdering.
3. **Tillräckligt jämförbara forskningsförutsättningar:** 1 + 2 gäller utom för de parametrar som förhandsregistreringen uttryckligen varierar; samma universumversion och klass; `inputs_verifiable=true` i båda; samma period och entry-modell. Jämförelser över olika universumversioner är diagnostik av *universumet*, inte av strategin.

Blockerade jämförelser: `inputs_verifiable=false` eller okänd kodversion ⇒ körningen får redovisas som "icke verifierbar", får inte ingå i någon jämförelse och får inte mata ett beslut; otillräcklig datakvalitet (`universe_quality_fail`, `universe_sparse_coverage`, kvalitets-FAIL i serier) ⇒ bara klass A/B-diagnostik om varför. Resultatsiffror från blockerade körningar skrivs aldrig in i en registrerings resultatavsnitt annat än under "Avvikelser".

## 4. Historiskt testprotokoll (klass C)

Gäller oförändrat enligt `STRATEGY_SPEC.md` §11: PIT-universum inklusive avnoterade instrument (§11.1); tester mot framtidsinformation per feature (§11.2); tidsordnad träning/validering/test utan överlapp och orörd testperiod tills parametrarna låsts (§11.3); walk-forward med resultatfördelning per fönster (§11.4); parameterstabilitet i grannskap (§11.5); rapportinnehåll (§11.6); 95 %-intervall med blockbootstrap över kalendermånader och redovisning per marknadsregim (§11.7); kostnadsscenarier ×1,0, ×1,5 och ×2,0 (§11.8); reproducerbar rapport från ett kommando med kodversion (§11.9) – nu kompletterad med R-002:s dataidentitet. F-001 inför inga nya obligatoriska statistiska tester eller prestationsgränser.

## 5. Acceptanskriterier (D-012; endast klass C)

Fastställda genom D-012 (2026-10-27) utifrån `STRATEGY_SPEC.md` §12, oförändrade:

- **A. Statistisk evidens:** nedre gränsen i 95 %-intervallet för EV efter kostnader > 0 R vid kostnad ×1,0, och positiv punktskattning vid ×1,5. Utan A är B ointressant.
- **B. Affärsmål** ("värt att gå vidare"): ≥ 300 testaffärer; EV efter kostnader ≥ 0,15 R; profit factor ≥ 1,3; ≥ 70 % walk-forward-fönster med positivt EV; max drawdown ≤ 20 % vid `risk_per_trade = 0.005`.
- **"Inget edge"** (avbryt eller omdefiniera): < 300 affärer; EV ≤ 0,05 R; PF < 1,1; < 50 % positiva fönster; drawdown > 25 %.
- **"Oklart":** resultat mellan kolumnerna kräver ett nytt beslut, inte fler parametersök.

Kriterierna får aldrig tillämpas på klass A eller B. Att en pilot- eller rekonstruerad körning "skulle ha klarat B" är inte en slutsats som får skrivas.

## 6. Förhandsbestämda jämförelser och märkning av hypoteser

- **Baslinje:** alfabetisk tickerordning vid samtidiga signaler (D-015, `priority=baseline`) – huvudscenario, utan strategiinformation.
- **Känslighet:** `seeded_random` med frön som skrivs in i registreringen innan körning; spridningen redovisas, frön justeras aldrig.
- **Forskningshypotes:** `research_hypothesis` (D-015) körs alltid som separat scenario, aldrig som standard; får kallas fördel först efter walk-forward på PIT-data mot både baslinje och slump.
- **Risktrappa:** endast som förhandsregistrerat scenario enligt D-017 (högst två varianter, steg loggade före körning, utvärderad på drawdown/sämsta dag/`HALTED`/EV per fönster – inte slut-equity).

Körningar utan tillräcklig PIT-kvalitet får användas för teknisk diagnostik av dessa scenarier (kör de, skiljer de sig, var avslås order) men aldrig för att utse en vinnande variant.

**Märkning:** en hypotes som uppstått ur data (pilotbilder, rekonstruerade körningar, "det såg ut som …") registreras som `[H]` med källan angiven – *"ur F-<nnn>, klass B"*. När samma hypotes senare testas i klass C ska testregistreringen hänvisa till ursprunget, så att resultatet aldrig framstår som oberoende bekräftelse av något som formulerades på samma eller överlappande data. Oberoende bekräftelse kräver data som inte användes när hypotesen formulerades (spec §11.3).

## 7. Arbetsflöde

1. **Registrera** hypotes, klass, parametrar, scenarier, mått, tillåtna/förbjudna slutsatser och beslutsregler (§2).
2. **Kontrollera dataklassificering och grindar:** universumversion och `universe_grade`; `coverage`; kvalitetsstatus i serier; för klass C att §4-grindarna är uppfyllda och verifierade.
3. **Lås** körparametrarna (de står i registreringen; `config_hash_normalised` bevisar att de inte ändrades).
4. **Kör** med befintliga lokala data – inga nya hämtningar som del av experimentet (D-026).
5. **Kontrollera** `input_manifest.json`, `experiment_fingerprint`, `inputs_verifiable`, `git_dirty`, `valid_for_evaluation` och `invalid_reasons` innan någon siffra läses.
6. **Redovisa** endast de slutsatser klassen tillåter; blockerade körningar redovisas som blockerade.
7. **Dokumentera** avvikelser och nästa beslut i resultatavsnittet; nytt beslut ⇒ D-xxx.

**Fiktivt exempel (instrumentneutralt).** F-007, klass B: "Hur många kandidatsignaler avslås med `not_in_universe` per kvartal i `massive-recon-…-last_observation` jämfört med pilotuniversumet, på samma 20 pilotserier?" Parametrar låsta till standard, scenario `baseline`, mått: avslag per orsak och kvartal, `unowned_bars`-andel, `coverage`. Tillåten slutsats: "andelen avslag före första observationsdatum är X % och beror på modellens startdatum". Förbjuden slutsats: "strategin tjänar mer/mindre med det rekonstruerade universumet". Stopp: `inputs_verifiable=false` eller kvalitets-FAIL i någon serie. Efter körningen: `valid_for_evaluation=false` med `universe_reconstructed` bekräftas, fingeravtrycket noteras, och beslutet som matas är om fler Massive-snapshots bakåt ska hämtas – inte någon parameter.

## 8. Omfattning

Dokumentation. Ingen kod, inga nya datakällor eller kostnader, inga ändringar i scanner, strategi, risk, simulering eller rapporternas säkerhetsfält, inga retroaktiva ändringar av befintliga forskningsresultat, inga påståenden om verifierad handelsfördel. Exempel och registreringar i Git är instrumentneutrala (inga tickers, FIGI, CIK).

## Versionshistorik
- 1.0.2 (2026-12-13): §1 rad A – R-003 genomförd; pilot är maskinläsbart ogiltig i båda simuleringsvägarna.
- 1.0.1 (2026-12-13): §1 rad A förtydligad – portföljauditen saknar i dag pilotskäl (R-003 föreslaget). Inga regler ändrade.
- 1.0 (2026-12-13): F-001 – första fastställda version.
