# QULLAMAGGIE_METHOD – källbelagd metodspecifikation

**Version:** 0.1 (2026-12-21, Claude). **Status:** forskningsunderlag, inte beslut. Ändrar inga regler i `STRATEGY_SPEC.md` v0.2.1 och inga tidigare resultat.

Syfte: beskriva hela Kristjan Kullamägis (Qullamaggies) arbetsprocess – inte bara breakout-setupen – och för varje del skilja på vad han faktiskt säger och vad vi lägger till. `STRATEGY_SPEC.md` förblir normativ för det som är implementerat; detta dokument är kartan över vad som *borde* automatiseras och hur säkert underlaget är.

## Källor och hur de lästes

Förstahandskällor, lästa som text 2026-12-21 (sammanfattade med egna ord, korta citat bara där exakt ordalydelse spelar roll):

| Kod | Källa |
|---|---|
| **S** | *My 3 timeless setups that have made me tens of millions* (jan 2021) – <https://qullamaggie.com/my-3-timeless-setups-that-have-made-me-tens-of-millions/> |
| **S-k** | Kullamägis egna signerade svar i kommentarsfältet på S (2021) |
| **EP** | *How to master a setup: Episodic Pivots* (nov 2021) – <https://qullamaggie.com/how-to-master-a-setup-episodic-pivots/> |
| **FAQ** | <https://qullamaggie.com/faq/> |
| **NQ** | *Nasdaq comparison late 90s vs today* – <https://qullamaggie.com/nasdaq-comparison-late-90s-vs-today/> |
| **L140** | *Lessons from a $140k loss* – <https://qullamaggie.com/lessons-from-a-140k-loss/> |

Inte genomgånget: inga originalvideor eller streams (en YouTube-sida saknade transkript; Twitch-klipp om hans scans hämtades inte). Sidan `trading-resources/` gav 404. Tredjepartssammanfattningar av hans videor används **inte** som belägg; där de nämns märks de `[2:a hand]` och är bara spår att verifiera. Hans egna resultatsiffror (t.ex. CAGR) är hans uppgifter, inte verifierade.

**Taggar** (utvidgar spec-taggarna `[Q]/[T]/[H]`): **D** = dokumenterat (källa anges) · **T** = tolkning av vad han menar · **A** = vår approximation för automatisering · **O** = okänt/saknat underlag.

## A. Marknadsmiljö

- **D** Breakouts fungerar i haussartade marknader; där är utfall på 10–20× initial risk vanliga (S). I svaga marknader: färre eller inga affärer (S-k). Han tittar på marknaden men "individual/group stock action trumps all" (S-k).
- **D (ej kontrollerat i källstickprovet 2026-12-21)** 10- och 20-dagars SMA är hans riktlinje för ledande momentumaktier; Nasdaqs starka perioder beskrivs som att index "surfar" 10/20 SMA (NQ). Uppgiften kommer från underagentens läsning av NQ och är inte självständigt verifierad; den säger dessutom inget om en på/av-regel för index.
- **O** Någon mekanisk indexregel (t.ex. "handla bara när Nasdaq SMA10 > SMA20") finns **inte** i de lästa förstahandskällorna. En läsare frågade just detta (S, kommentar) utan synligt svar. Bredd (breadth) nämns inte. **Läsarkommentar, inte hans uttalande:** i kommentarsfältet på S skriver en *läsare* att "bullish markets" betyder att SPX 10-SMA > 20-SMA och båda stiger (kontrollerat 2026-12-21: kommentaren är inte signerad av Kullamägi och har inget svar från honom). Den är därför inte belagd som hans regel. `[2:a hand]`: TradingView-skript och stream-anteckningar tillskriver honom ett Nasdaq 10>20-filter – inte heller verifierat.
- **T** Marknadsläget styr *hur mycket* han handlar (antal, storlek), inte en binär på/av-knapp; individuell styrka kan väga tyngre.
- **A** Regimvarianter beräknas som features (`scanner/regime.py`): close > SMA20 (spec §9 `[H]`), SMA10 > SMA20 (`[H-2nd]`), SMA10 > SMA20 med stigande lutning (`[H]`). Ingen är aktiv; de prövas som förhandsregistrerade varianter.

## B. Urval av ledande momentumaktier

- **D** Han scannar efter de 1–2 % av aktierna som gått upp mest över 1, 3 och 6 månader (S); scannerna körs veckovis (S-k). Exakta scaninställningar finns inte på sajten – han hänvisar till en länk i sin Twitter-bio (S-k), som inte hittades.
- **D** "För tunn" betyder låg dollaromsättning (S-k). Tillfrågad om rangordning av faktorer svarade han i ordningen: likviditet; stor rörelse/surfar 10/20/30-MA och momentum senaste månaderna; ADR %; volym och kvartalsvinsttillväxt (S-k, utan förklaring).
- **D** ADR % = 100 × (medel av 20 dagars high/low − 1) (FAQ). *Projektets `adr20` (`scanner/features.py`) har exakt denna definition, uttryckt som kvot.*
- **O** Lägsta pris, volym, dollaromsättning eller ADR för urval anges inte i förstahandskällorna. `[2:a hand]`-trösklar som cirkulerar motsäger varandra.
- **A** Tvärsnittsrankning av 21/63/126-dagarsavkastning inom dagens universum, topp `top_pct` (`scanner/leaders.py`). Rankingen kräver ett brett universum; med pilotens ~20 överlevare är den meningslös och flaggas NA under `min_universe`.

## C. Common Breakout (S, avsnittet om breakouts)

| | Innehåll | Tagg |
|---|---|---|
| Föregående rörelse | 30–100 %+ under de senaste 1–3 månaderna, oftast över några dagar till några veckor | D |
| Konsolidering | ordnad rekyl och konsolidering med högre bottnar och smalnande intervall, 2 veckor–2 månader; priset "surfar" stigande 10/20-MA, ibland 50 | D |
| Former | flat kanal, symmetrisk eller fallande triangel; på dagsgraf ibland high tight flag; fungerar på vecko-, dags- och intradagsgraf | D |
| Trigger | intervallexpansion ur konsolideringen | D |
| Volym | inget numeriskt volymkrav för breakouts i S | O |
| Entry | brott över opening range high (första 1-, 5- eller 60-minutersstapeln); dagsgrafshandlare kan köpa när breakouten börjar; föregripande köp möjligt men "inte lika effektivt"; köper ibland rekylen efter missad breakout (S-k); mest marknadsorder (S-k) | D |
| Stop | dagens lägsta; aldrig vidare än aktiens ADR/ATR | D |
| Vilken nivå som är "breakoutnivån" | inte definierad numeriskt; i bilderna är det konsolideringens övre gräns/den smala zonen före brottet | T |
| Automatisering | spec §2–6, `scanner/` och `signals/` | A |

Tolkning som påverkar koden: "smalnande intervall" och "högre bottnar" är visuella bedömningar. Projektets tredjedelsmått (spec §3) är en rimlig men grov approximation; se `GAP_ANALYSIS.md` G-S1/G-S2 för två strukturella egenskaper som avviker från den visuella beskrivningen.

## D. Episodic Pivot (EP, korsläst med S)

| | Innehåll | Tagg |
|---|---|---|
| Katalysator | oväntad nyhet; rapporter och guidning ger bäst resultat; även politiska/regulatoriska, FDA/bioteknik (svårast), kontrakt, samt sektor-EP utan bolagsspecifik nyhet | D |
| Gap | minst 10 % | D |
| Volym | Tre uppgifter, hålls isär: (1) *krav* – stor volym ska finnas, om inte pre-market så under de första 5–10 minuterna efter öppning (S, EP-avsnittet, stycket direkt efter artikelns första rapportexempel, som börjar "An EP needs to be a gap of 10%+"); (2) *ideal* – aktien handlar hela sin genomsnittliga dagsvolym inom de första 15–20 minuterna "eller ännu snabbare" (EP, "What is an EP?"); (3) *iakttagelse* – de bästa har ofta handlat sin dagliga snittvolym inom 15–30 minuter (S, "The steps to this setup"). Volym är det viktigaste (EP) | D |
| Föregående förlopp | bäst efter 3–6+ månaders sidledes rörelse eller en aktie som inte rusat; undvik en ny EP strax efter en tidigare EP | D |
| Fundamenta | helst tresiffrig årlig tillväxt i vinst per aktie och försäljning; tvåsiffrig fungerar; stor analytikerslagning och höjd guidning föredras | D |
| Entry | 1-minuters opening range high, ofta tillägg på 5-minuters highs; annars 5- eller 60-minuters high | D |
| Stop | dagens lägsta; avstånd högst 1× ADR/ATR, som mest 1,5× | D |
| Frekvens | koncentrerad till 3–4 veckor per rapportsäsong | D |
| Exits | ingen egen regel i EP; trailing med 10/20-MA, eller 20/50 enligt egna regler (S) | D/O |
| Automatisering | gap och volym är mätbara; katalysatorns art och "oväntad" kräver nyhets-/rapportdata; volym första 15–30 min kräver minutdata | A |

## E. Parabolic Short (S)

- **D** Storbolag upp 50–100 %+ på dagar–veckor; småbolag 300–1000 %+; 3–5+ raka uppdagar. Entry: blanka 1- eller 5-minuters opening range low; öppnar den rakt upp, vänta på första röda 5-minutersstapeln; alternativt misslyckad studs mot VWAP (enda intradagsindikatorn han använder). Stop: dagens högsta, eller återtagen VWAP. Mål: 10- och 20-dagars MA. Utfall ofta 5–10× risk. Hans största förluster kommer från blankning (FAQ, L140).
- **D** Spegelvariant (parabolic long): efter 50–60 %+ fall på några dagar, köp opening range high eller första gröna 5-minutersstapeln.
- **O/T** Kräver intradagsdata och blankning. **Om blankning alls är möjlig på svenskt ISK är inte verifierat** och troligen inte tillåtet (ny fråga Q-012). Setupen kan därför bara byggas som signal/forskning tills det är utrett.

## F. Risk och positionsstorlek

- **D** Risk per affär: "oftast 0,3–0,5 %, sällan över 1 %", beroende på likviditet och övertygelse (FAQ); S anger 0,25–1 % och 0,5–1,5 % för konton under några miljoner. *`RISK_MODEL.md` §1 citerar bara S; FAQ:s lägre nivå bör läggas till vid nästa revision.*
- **D** Positionsstorlek 5–25 %, oftast 10–15 % (FAQ); 10–20 % (S); aldrig över 30 % i en aktie över natten (S).
- **D** Stoppar: både mentala och hårda, alltid marknadsstopp, aldrig limit; åsidosätter sällan en stop (FAQ). Minska storleken tills man litar på sina setups (S-k).
- **O** Max antal positioner, total öppen risk, korrelationsgränser, förlustgränser: inte angivet. Projektets §2 i `RISK_MODEL.md` är därför helt vår konstruktion.

## G. Positionshantering

- **D** Efter 3–5 dagar: sälj 1/3–1/2, flytta stop till breakeven; trail resten med 10- eller 20-MA beroende på hur snabb aktien är; nybörjare: 10-MA och exit vid första *stängning* under (S). Erfarna använder mer omdöme (S-k).
- **A** Implementerat i `backtesting/trades.py` (partial dag 3, SMA10-trailing, beslut på stängning, exekvering nästa öppning).
- **O** Hur han väljer 10 vs 20 för en given aktie ("hur snabb") är inte kvantifierat.

## H. Arbetsrutin och bevakningslistor

- **D** Morgonrutin (europeisk tid): scans och Twitter; därefter pre-market movers och egna innehav; under rapportsäsong rapport-gappers; strax före USA-öppning stora gappers och deras orsaker (FAQ). Veckovisa momentum-scans (S-k). Har byggt en databas med tusentals historiska setups och rekommenderar att studera alla amerikanska aktier så långt bakåt som möjligt (S); för EP: studera hundratals själv (EP).
- **A** Systemets motsvarighet: (1) veckovis ledarscan → bevakningslista, (2) daglig setup-bedömning på listan efter stängning, (3) pre-market: gappers/EP-kandidater med katalysator, (4) order på opening range. Endast (2) finns i dag, och bara för breakouts.

## I. Diskretion och förväntningar

- **D** Träffsäkerhet 25 % 2019 (FAQ); "wildly profitable" med 25–30 % (S). Mål 5–20+ R; ibland 30–50 R+ (S). Största drawdown 50 % (2014), försöker hålla dem till 15–20 % (FAQ).
- **D** Han beskriver uttryckligen diskretion: storlek efter övertygelse, setup-urval "it's your job to figure it out", egna säljregler för EP, erfarna avviker från strikt 10-MA (S, S-k, FAQ). Inlärningstid 3–8 rapportsäsonger (S, EP).
- **Konsekvens:** hans resultat är resultatet av en diskretionär process med fet högersvans. En mekanisk version kan inte antas reproducera dem; låg träffprocent gör dessutom att stora urval krävs innan något kan sägas om förväntat värde (jfr spec §12: ≥ 300 affärer).

## J. Vad som kan automatiseras

| Del | Objektivt definierbart | Kräver mönsterbedömning | Saknar underlag |
|---|---|---|---|
| Marknadsmiljö | index vs MA | hur mycket "individuell styrka trumfar" | indexregel, bredd |
| Ledarurval | 1/3/6-mån rankning, ADR, dollaromsättning | "grupp-styrka" | trösklar, universumstorlek |
| Breakout | prior move, MA-läge, djup, längd | "ordnad", "smalnande", "högre bottnar", breakoutnivå | volymkrav |
| EP | gap ≥ 10 %, relativ volym, tillväxtsiffror | "oväntad", katalysatorns kvalitet | – |
| Parabolic | uppgång, raka uppdagar, VWAP | "vänta på rätt setup" | blankning på ISK |
| Entry/stop | ORB, LOD, ADR-tak | val av 1/5/60 min | – |
| Hantering | partial 3–5 d, 10/20-MA | 10 vs 20, erfaren diskretion | – |
| Storlek | % risk, max % per aktie | storlek efter övertygelse | portföljgränser |

## Versionshistorik
- 0.1.1 (2026-12-21): efter eget källstickprov (S, EP, FAQ lästa direkt): §D volym delad i krav 5–10 min (S), ideal 15–20 min (EP), iakttagelse 15–30 min (S); §A SPX 10>20-regeln märkt som läsarkommentar; NQ-uppgiften märkt som ej självständigt kontrollerad. Inga regeländringar.
- 0.1 (2026-12-21): första version efter läsning av S, S-k, EP, FAQ, NQ och L140. Inga regeländringar.
