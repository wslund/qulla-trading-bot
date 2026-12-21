# GAP_ANALYSIS – Qullamaggies metod mot projektets implementation

**Version:** 0.1 (2026-12-21, Claude). **Status:** analys och förslag; inga beslut. Underlag: `QULLAMAGGIE_METHOD.md` (källor S, S-k, EP, FAQ, NQ, L140), kod vid `8ff8461`, `STRATEGY_SPEC.md` v0.2.1, `RESEARCH_PROTOCOL.md` (F-001), `experiments/F-002.md`, D-001–D-027.

Grundregel för läsningen: allt som sägs om *beteende* nedan kommer från kod och tester. Inget kommer från pilot- eller rekonstruerade körningsresultat (klass A/B), och inget här säger något om lönsamhet.

## 1. Sammanfattande bedömning

Projektet är starkt där få tradingprojekt är starka: tidskonvention (T−1), splithantering, fyllningspolicy, portföljredovisning, identitet, reproducerbarhet och märkning av vad en körning får användas till. Det är en solid **exekverings- och forskningsplattform för en enda setup**.

Det är svagt i förhållande till slutmålet – att automatisera Qullamaggies *process*:

1. Processen börjar hos honom med en **tvärsnittsscan av hela marknaden** (topp 1–2 % över 1/3/6 mån). Projektet bedömer en ticker i taget och har lokalt ~20 serier. Utan bredd finns ingen ledarscan, och alla senare steg arbetar på fel population.
2. **Två av tre setups saknas** (Episodic Pivot, Parabolic Short), liksom marknadsmiljön.
3. **Ingen väg till klass C-evidens med 0 kr bakåt i tiden** (D-026, D-024): ett PIT-universum för 2016–2025 kan inte byggas gratis. Den enda gratis källan till äkta PIT är U0-arkivet *framåt* från 2026-11-01.

## 2. Svar på de tio frågorna

**1. Vad är implementerat?** Breakout-setupens dagsdel (spec §2–3), breakout-trigger och två entrymodeller (dagsstop-surrogat och ORB på minutdata), LOD-/ADR-stop, partial dag 3 + breakeven, SMA10-trailing, riskbaserad storlek med hela aktier, kostnader/FX, portföljmotor med reservationer och gränser, universummodell med identitet och bitemporalitet, diagnostiska grafer.

**2. Korrekt enligt källorna?** ADR-definitionen (FAQ, exakt), ORB-entry och LOD-stop med ADR-tak (S), partial 1/3 efter 3 dagar + breakeven (S, inom 3–5 d och 1/3–1/2), trailing på första stängning under 10-MA (S, nybörjarregeln), max 30 % per aktie (S), risk per affär inom intervallet (S/FAQ).

**3. Förenklat/approximerat (`[T]`)?** Prior move (63 d), konsolidering (tredjedelsmått för tightness och higher lows), breakoutnivån (högsta high efter toppen), "surf"-reglerna (antal stängningar under SMA20), dagsstop-surrogatet, valet 5 min för ORB, 10-MA låst. Se §3 för två strukturella egenskaper.

**4. Saknas helt?**
- G-P1 Tvärsnittsrankning/ledarscan (S) – *nu finns en forskningsmodul, `scanner/leaders.py`, men ingen data att köra den på brett.*
- G-P2 Marknadsmiljö (S, NQ) – *forskningsmodul `scanner/regime.py`, ingen indexserie lokalt, inget filter aktivt.*
- G-P3 Episodic Pivot: gap/volym/katalysator/tillväxt, rapportdatum, pre-market.
- G-P4 Parabolic Short/long: detektion, intradag-VWAP, blankning.
- G-P5 Bevakningslistor och arbetsrutin (vecka/dag/pre-market) som körbart flöde.
- G-P6 Prioritering mellan setups med strategiinformation (D-015 har bara förhandsregistrerad hypotes).
- G-P7 Rapportblackout, sektor/grupp-styrka (data saknas).
- G-P8 Live-/papperskedja: mäklare, orderavstämning (Q-001, fas 7).

**5. Behålla?** Allt i `data/` (schema, prisbas, kvalitet, append-only), `universe_model`/`backtesting/universe.py` (D-020–D-027), `signals/` (register, trigger, ORB), `risk/`, portföljmotorn, manifest/identitet (R-002), F-001-protokollet. Det är den del som gör senare evidens trovärdig.

**6. Förbättra/bygga om?**
- Scannerns struktur: från *per ticker* till *population per dag* (universum → ledare → setup-detektorer → rangordning). Kandidattabellen och motorn behöver inte byggas om – de tar redan rader per (ticker, T).
- Breakout v0.3 (förhandsregistrerade varianter, inte nu): G-S1, G-S2 och P-002a–i.
- Informationsmängder per tidpunkt: dagens features följer "känt vid T−1". EP behöver "känt vid öppning T" (gap, första minutvolym) och parabolic "känt intradag" – det ska vara uttryckliga, testade informationsnivåer, inte undantag.
- `scanner/plot.py` är ett granskningsverktyg men olämpligt för märkning (visar staplar efter T, regelutfall och framtidssplitjusterade priser) – `labeling/window.py` löser det för märkning och ML.

**7. Objektivt definierbart:** se `QULLAMAGGIE_METHOD.md` §J: avkastningsrankning, ADR, dollaromsättning, MA-lägen, prior move, gap ≥ 10 %, relativ volym, raka uppdagar, ORB/LOD/VWAP, partial/trailing.

**8. Kräver mönsterbedömning:** "ordnad" konsolidering, "smalnande", "högre bottnar" som svingstruktur, vilken nivå som är pivot, om en setup är mogen, katalysatorns kvalitet, 10 vs 20-MA, storlek efter övertygelse.

**9. Saknar underlag:** exakta scantrösklar, indexregel, volymkrav vid breakout, portföljgränser, blankning på ISK (Q-012).

**10. Datablockerare för validering:** (a) inget PIT-universum bakåt till 0 kr; (b) lokalt bara ~20 överlevande serier – för smalt för både ledarscan och statistik; (c) splitdata för Alpaca-serier kommer från Yahoo (villkorsskuld, D-026; F-002B visade att alla 20 Alpaca-serier saknar fullständig `split_ratio`); (d) inga rapportdatum/fundamenta; (e) ingen indexserie; (f) minutdata bara per kandidatdag, med luckor (`orb_incomplete`); (g) realtidsdata för live-ORB/EP är troligen inte gratis (ej verifierat; konflikt med 0 kr-ramen).

## 3. Två strukturella egenskaper i nuvarande breakout-mekanisering

Funna vid kodläsning 2026-12-21, inte ur körningsresultat. Fastlåsta som *karaktäriseringstester* i `tests/test_scanner_characterization.py` (de dokumenterar beteendet; de godkänner det inte). Taggas `[H]` med ursprung "kodgranskning 2026-12-21" enligt F-001 §6.

- **G-S1 – prior move krymper med konsolideringens ålder.** Toppen är högsta stängning i 63-dagarsfönstret t.o.m. T−1, och uppgången mäts från lägsta stängning *före toppen inom samma fönster*. Varje konsolideringsdag tar därför bort en dag av uppgången. Testet: samma 40 %-uppgång över 30 dagar läses som 40 % efter 15 konsolideringsdagar och < 30 % efter 40 – samma bas fälls av `prior_move` bara för att tiden gått. Källan beskriver uppgången som något som skett *före* konsolideringen (S). Relaterat: P-002c/P-002i (ur bilder) har sett symptomet; detta är mekanismen. Förslag (v0.3-variant, förhandsregistreras): mät uppgången i ett fönster som slutar vid toppen, inte vid T−1.
- **G-S2 – breakoutnivån ignorerar toppdagens high.** Toppen definieras på stängning; breakoutnivån är högsta high i (topp, T−1]. Toppdagens egen high – ofta basens högsta punkt – ingår inte, så en "breakout" kan triggas under basens tak. Det kan vara avsiktligt i fallande trianglar (brott ur den smala zonen) men är inte beskrivet i specen. Förslag: rapportera båda nivåerna och förhandsregistrera en variant `pivot = max(high, sista k dagarna)` mot `max(high, (topp−1, T−1])`.
- **Motstridighet – kontrollerad 2026-12-21, kommentar rättad:** `rules.py` kommenterade ADR-regeln "[H] source says ADR is not a selection criterion". Källstickprovet fann inget sådant uttalande i S (brödtext eller kommentarer); kommentaren och `SCANNER.md` §7 är rättade, regelns logik, standardläge (av) och `RULE_TAGS` är oförändrade. Ursprunglig notering: I kommentarsfältet (S-k) rangordnar han ADR % som tredje viktigaste faktor. Uppgifterna utesluter inte varandra (en faktor kan vägas utan att vara ett hårt filter), men taggens formulering bör kontrolleras mot S innan regeln diskuteras vidare.
- **Ny `[Q]`-uppgift:** FAQ anger risk "oftast 0,3–0,5 %" och positionsstorlek 5–25 % (oftast 10–15 %). `RISK_MODEL.md` §1 citerar bara S.

## 4. Rekommenderad väg till hela metodiken

Planen utgår från processen, inte från dagens scanner. Varje milstolpe är egen PR med tester, och inget aktiveras i strategin utan förhandsregistrering och ägarbeslut.

| M | Innehåll | Kräver | Ger |
|---|---|---|---|
| **M0** (denna omgång) | Metodspec, gap-analys, AI-förstudie; forskningsmoduler `leaders`, `regime`, `labeling`; karaktäriseringstester | – | karta + byggstenar |
| **M1 Bredd** | Dagsdata för hela US-stamaktieuniversumet från befintlig Alpaca-källa (0 kr) styrt av U0/Massive-listor; indexserier (QQQ/SPY); splittar från Alpaca corporate actions i stället för Yahoo | ägarens godkännande av hämtning; villkor lästa | ledarscan möjlig, Yahoo-skuld avvecklas |
| **M2 Processmotor (forskning)** | Daglig pipeline: regim → ledarscan → setup-detektorer (breakout v0.2.1 oförändrad + v0.3-varianter, EP-detektor på daglig gap/volym, parabolic-detektor som signal) → bevakningslista → orderplaner. Uttryckliga informationsnivåer (T−1, öppning T, intradag) | M1 | "Qullamaggies morgon" som körbar rapport |
| **M3 Skuggläge (prospektiv PIT)** | Varje kväll/morgon: beslut och bevakningslistor skrivs med tidsstämpel, hashas och arkiveras innan marknaden öppnar; utfall läses i efterhand. Förhandsregistreras som F-003 | M2, U0-arkivet | **enda 0 kr-vägen till klass C-liknande evidens** – dock långsam (månader–år för ≥ 300 affärer) |
| **M4 Märkning** | Blind märkning av `pit_window`-fönster (protokoll i `AI_FEASIBILITY.md` §4); mät scannerns precision/recall mot mänskliga etiketter och etikettörens självkonsistens | M1 (bredd för urval) | svar på "fångar scannern det en människa ser?" |
| **M5 Modell B (tabulär)** | Gradient boosting på numeriska features, utvärderad mot etiketter (mönster) och mot skuggutfall (affär), tidsdelad med purge/embargo | M4, M3 | mätbart mervärde eller inte |
| **M6 Sekvens-/bildmodell** | Liten CNN/1D-CNN på RTX 5060 Ti, **endast** om M5 visar kvarstående gap mot etiketterna | M5, GPU-dator | visuell bedömning |
| **M7 Papper → live** | Mäklar-API (Q-001), orderavstämning, nödstopp; paper trading före live; uttryckligt ägarbeslut | Q-001, Q-007, Q-008, Q-012 | automatiserad exekvering |

De tre viktigaste stegen härnäst: **M1** (bredd – blockerar allt annat), **M3** (skuggläge – den enda vägen till verklig evidens inom 0 kr), **M4** (märkning – det enda sättet att mäta mönsterbedömningen som AI ska efterlikna).

## 5. Vad som inte kan uppnås med dagens resurser

- Historisk prestationsutvärdering (klass C) för 2016–2025: blockerad av PIT-universum (D-026). Ingen mängd modellering ändrar det.
- Exakt EP-filtrering på "oväntad" nyhet: kräver nyhets-/rapportdata; gratis delväg är SEC EDGAR (rapportdatum via 8-K, finansiella siffror via XBRL) – ej utrett i detalj, kräver ägarbeslut om hämtning.
- Parabolic Short i drift: troligen omöjligt på ISK (Q-012).
- Live-ORB/EP med realtids-SIP: troligen inte gratis (ej verifierat).

## Versionshistorik
- 0.1 (2026-12-21): första version.
