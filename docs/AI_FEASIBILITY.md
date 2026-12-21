# AI_FEASIBILITY – AI/ML för Qullamaggie-bedömningar och RTX 5060 Ti

**Version:** 0.1 (2026-12-21, Claude). **Status:** genomförbarhetsanalys. Inget installerat, inga modellvikter hämtade, ingen träning startad. Kompletterar `PROJECT_MASTER.md` §5 (Modell A/B) och Q-006.

Källnivåer: **[P]** primär/officiell, **[S]** seriös sekundär, **[F]** förhandstryck (preprint), **[E]** egen ingenjörsbedömning, **[O]** ej verifierat. GPU- och litteraturuppgifterna nedan kommer från sökresultat; de fullständiga sidorna öppnades inte. Verifiera versionsnummer mot leverantören innan något installeras.

## 1. Vad AI ska lösa – och vad den inte ska röra

Kandidater för AI är de delar som `QULLAMAGGIE_METHOD.md` §J klassar som mönsterbedömning: ordnad/smalnande konsolidering, svingstruktur med högre bottnar, mognad ("redo" kontra "behöver mer tid"), sammanvägning av många egenskaper. Riskmotor, positionsstorlek, stoppar, datakrav och PIT-regler förblir deterministiska och oberoende av ML (PROJECT_MASTER §3, princip 1).

## 2. Fyra alternativ

| | A Regelmotor | B ML på numeriska data | C Visuell AI | D Hybrid |
|---|---|---|---|---|
| Vad | fasta regler (i dag) | GBM på features / 1D-CNN på OHLCV-sekvenser | CNN/ViT på renderade grafer; eller multimodal språkmodell | regler för data, risk, universum och grovfilter; ML för rangordning/mönsterbetyg |
| Datakrav | inga etiketter | hundratals–tusentals etiketter eller utfall | tusentals etiketter (CNN), färre för finjustering | som B, stegvis |
| Beräkning | CPU, sekunder | CPU räcker för GBM; GPU hjälper 1D-CNN | GPU | CPU först, GPU vid behov |
| Reproducerbarhet | full | hög (fröad, versionerad) | medel (rendering + vikter måste versioneras) | hög om ML-delen versioneras |
| Tolkningsbarhet | full | god (feature-viktning, SHAP) | låg | regeldelen full, ML-delen medel |
| Överanpassningsrisk | låg–medel (trösklar) | medel–hög | hög | hanterbar: ML bara där mervärde visats |
| Styrka | spårbar, testad | fångar samspel mellan mått | närmast "hur han ser grafen" | bäst motiverbar |

Evidens: Jiang, Kelly & Xiu (*Journal of Finance* 2023, "(Re-)Imag(in)ing Price Trends") tränade CNN på OHLC-bilder av dagsstaplar och fann prediktiv information för 5/20/60 dagars avkastning som skiljer sig från momentum/reversal [P]. Det visar att bildrepresentationen kan bära signal – inte att den kan lära sig *en viss traders* bedömning. Ingen trovärdig publicerad studie hittades som lär sig en enskild diskretionär traders setup-omdömen från hans eller andras etiketter [O: inget funnet]. Tidsserie-foundationmodeller (Chronos, TimesFM, Moirai) slog inte GBM på dagliga överavkastningar i en jämförelse över 94 länder [F]; de är inte förstahandsval här.

**Rekommendation: D, i den ordningen** – A utökas först (ledarscan, regim, EP/parabolic-detektorer); därefter B (tabulär GBM) mot mänskliga etiketter; C bara om B lämnar ett mätbart gap. Skäl: (1) mönsterbedömningen är i grunden en *ranknings-/klassificeringsuppgift på kandidater som regler redan hittat*, där tabulära modeller är starka och billiga; (2) etiketter kommer att vara få (en människa märker kanske 1 000–3 000 fönster), vilket gynnar B framför C; (3) visuella modeller blir först relevanta när etiketterna fångar något som features inte uttrycker – det kan mätas (§5).

En stor multimodal språkmodell som "domare" rekommenderas inte som beslutsfattare: den är inte tränad på hans bedömningar, svaren varierar med promptformulering och den kan inte valideras utan samma etiketter som en specialiserad modell. Den kan prövas som *förmärkningshjälp* eller nollbaslinje mot etiketterna, aldrig i orderkedjan.

## 3. Skydd mot framtidsinformation i ML-kedjan

| Steg | Läckväg | Skydd |
|---|---|---|
| Grafgenerering | staplar efter T; framtida splittar i justerade priser; regelutfall i bilden | `labeling/window.py`: bara staplar < T, splitjustering på serien kapad vid T−1, normalisering mot close[T−1], `blind_view` utan ticker/datum (testat) |
| Splitjustering | bakåtjustering med senare splittar avslöjar uppgång | samma; plus nivåfeatures uttrycks som kvoter (redan i `features.py`) |
| Urval av fönster | att välja "kända vinnare" att märka | urval genom förhandsregel (t.ex. alla scannerkandidater + slumpade icke-kandidater per kvartal), registreras innan märkning |
| Märkning | etikettören ser utfallet eller känner igen aktien/perioden | blinda fönster; `SetupLabel.saw_future_bars` / `saw_scanner_result` → `training_exclusions` |
| Träning | överlappande fönster mellan träning och test | tidsdelning med purge och embargo (López de Prado, *Advances in Financial ML*, kap. 7 [S]) |
| Utvärdering | upprepad modelljämförelse på samma testdata | låst testperiod; Probability of Backtest Overfitting (Bailey m.fl. [P]) vid många varianter |
| Survivorship | etiketter bara på överlevare | urvalsramen redovisas; affärsutvärdering bara i klass C/skuggläge |

## 4. Mänskligt märkta grafer – protokoll (förslag)

1. **Urvalsram (förhandsregistrerad):** per kvartal alla kandidatrader från regelscannern + lika många slumpade rader med prior move ≥ 20 % som *inte* är kandidater + några slumpade rader utan krav. Det mäter både scannerns missar och falsklarm.
2. **Fönster:** `pit_window(series, T, bars=120)`, renderat utan axelvärden, ticker och datum. Ingen PASS/FAIL-ruta.
3. **Etikett** (`labeling/labels.py`): `setup_type` (breakout/EP/parabolic/none/unsure), `quality` 1–5, `maturity` (forming/ready/extended), etikettörens pseudonym, tid, protokollversion. Etiketter lagras skilt från utfall (`data/labels/`, git-ignorerat).
4. **Kvalitetsmått före modellering:** etikettörens självkonsistens (samma fönster visas igen efter veckor, utan att etikettören vet det) och, om möjligt, en andra etikettör. Låg samstämmighet betyder att uppgiften är dåligt definierad – då hjälper ingen modell.
5. **Etikettkälla:** projektägaren, kalibrerad mot exempel i hans egna källor (S, EP visar diagram). Hans egna diagram kan inte användas som träningsdata (upphovsrätt, för få); de används för att kalibrera etikettören.

## 5. Hur vi testar om AI tillför något

Två skilda frågor, aldrig sammanblandade:

- **Mönsterfrågan** (kan besvaras med historiska data, klass B räcker): förutsäger modellen den mänskliga etiketten bättre än regelscannern? Mått: precision/recall/AUC för "ready breakout" på tidsdelad testmängd; baslinjer: regelscannern (A), logistisk regression på samma features, GBM (B). Förhandsregistreras som F-nnn med låst testperiod. Kriterium skrivs före körning.
- **Affärsfrågan** (kräver klass C eller skuggläge): ger urvalet högre EV efter kostnader än regelscannern på samma dagar? Testas bara prospektivt (GAP_ANALYSIS M3) eller på verifierat PIT-universum, enligt D-012. En modell som vinner mönsterfrågan har *inte* därmed visat edge.

## 6. RTX 5060 Ti 16 GB – genomförbarhet

**Fakta (sökresultat, verifiera före installation):** Blackwell-chip GB206, 4 608 CUDA-kärnor, 180 W, 16 GB GDDR7 på 128 bit ≈ 448 GB/s [P/S]. Compute capability 12.0 (sm_120) för konsument-Blackwell [P]. Krav: CUDA 12.8 eller senare [P], drivrutin R570 eller senare [P-forum], och på Linux **endast de öppna kärnmodulerna** stöder Blackwell [P]. PyTorch stöder sm_120 sedan 2.7 (cu128-hjul); senare versioner har gått över till CUDA 13-hjul [P, exakt aktuell version O]. Kända problem rapporterade för sm_120: bitsandbytes (fel utdata), xformers/FlashAttention-3 saknar kärnor; vLLM och llama.cpp fungerar med rätt bygge [S/community, O].

**Vad som ryms i 16 GB** [P för vikter, E för resten]:
- Små specialiserade modeller (ResNet-18/50, ViT-S, 1D-CNN, små transformers på 120×5-sekvenser): träning med blandad precision ryms med god marginal [E]. Våra fönster är små; träning tar minuter–timmar.
- Multimodala modeller för inferens: Gemma 3 12B (int4 ≈ 6,6 GB vikter) och Qwen3-VL 8B ryms; 27–32B är i praktiken för stora med kontext [P/E].
- Finjustering av 7–8B-språkmodeller: QLoRA ryms (~6 GB enligt Unsloth [P]), men QLoRA bygger normalt på bitsandbytes – sm_120-problemen ovan måste testas först.
- Tidsserie-foundationmodeller (Chronos-Bolt ≤ 205M, TimesFM 2.5 200M) ryms lätt, men evidensen för avkastningsprognoser är svag [F].

**Värde för projektet:**

| Användning | Värde nu | Kommentar |
|---|---|---|
| Tabulär ML (M5) | inget | CPU räcker |
| Liten bild-/sekvensmodell (M6) | medel, senare | rätt verktyg om M5 visar gap; GPU gör iteration snabb |
| Multimodal modell som märkningshjälp/nollbaslinje | låg–medel | billig att prova lokalt; aldrig i orderkedjan |
| Separat AI-tjänst över LAN | senare | en liten HTTP-tjänst som tar ett `pit_window` och returnerar betyg + modellhash; huvudboten ska fungera identiskt utan den |
| Undvika externa API-kostnader | ja | allt ovan kör lokalt |

**Slutsats:** en mindre specialiserad modell tränad på egna blinda etiketter är bättre lämpad än en stor generell modell, och den behöver inte GPU förrän i M6. Datorn är en rimlig framtida resurs men inte en flaskhals; flaskhalsen är etiketter och bredd i data.

**Antaganden och saknade uppgifter:** CPU, RAM, lagring och OS på GPU-datorn är okända. Rimligt minimum [E]: Linux (öppna NVIDIA-moduler, drivrutin ≥ R570), 32 GB RAM, 6–8 kärnor, 1 TB NVMe. Behövs: exakt OS/distribution och kärnversion, nätagg (LAN-hastighet), strömförsörjning, och om datorn kan stå på vid schemalagda körningar.

## 7. Ordning

Inget AI-ramverk installeras före M4. Första ML-steget (M5) använder scikit-learn/LightGBM på CPU – ett nytt beroende som kräver ägarbeslut. GPU-stacken (PyTorch med CUDA för sm_120) blir aktuell först i M6.

## Versionshistorik
- 0.1 (2026-12-21): första version.
