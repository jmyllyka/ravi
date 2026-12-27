# Raviavustaja – Muistikirja, arkkitehtuuri ja pelistrategiat

Tämä dokumentti kokoaa yhteen Suomen raveihin rakennetun Raviavustaja-järjestelmän teknisen arkkitehtuurin, 365 päivän historiatestin (`.backtest_cache/`, 3 341 lähtöä) keskeiset löydökset sekä tuotantokäytössä olevat Kaksari- ja V-pelistrategiat.

---

## 1. Järjestelmän arkkitehtuuri

Järjestelmä on rakennettu modulaariseksi Python-putkeksi, joka hakee päivän ravidatan, analysoi hevoset segmenttikohtaisesti, luo staattis-dynaamisen GitHub Pages -raportin ([index.html](index.html)) ja lähettää tiivistelmän Gmailiin.

### Moduulit ja vastuualueet

| Moduuli | Vastuualue |
|---|---|
| `models.py` | Tietorakenteet (`PastStart`, `DriverStats`, `HorseEntry`, `HorseAnalysis`, `RaceAnalysis`, `VGameSystem`, `VGameLeg`, `DailyReport`). |
| `tracks.py` | Suomalaisten raviratojen koordinaatit, lähtörataprofiilit (`auto` ja `volt` juoksuradat 1, 6, 7) sekä pää- ja maakuntaratojen suodatin (`MAJOR_TRACK_NAMES`, `CONDITIONAL_T_TRACKS`). |
| `data_fetcher.py` | Veikkauksen Toto-rajapintojen haku (`/card/{id}/races`, `/race/{raceId}/runners`, `WIN`/`QUINELLA`/`Toto4–Toto76`-poolit, poisjäännit, `specialCart`, kengitys) ja Open-Meteo sää-/arkistohaku. |
| `comment_analyzer.py` | Valmentaja- ja ennakkokommenttien haku julkisista RSS-lähteistä (`mtvuutiset.fi`, `teivo.fi`, `oulunravit.fi`, `jokimaanravit.fi`, `mikkelinravirata.fi`, `turunhippos.fi`) sekä analyysi Google Gemini API:lla (`gemini-2.5-flash`, asteikko `-2 .. +2`). |
| `trainer_tracker.py` | Kommenttihistorian tallennus (`trainer_comments.json`), tulosten päivitys ja valmentajakohtaisen historiallisen osumatarkkuuden (`reliability_multiplier`) laskenta. |
| `analyzer.py` | 6-muuttujan pisteytysmoottori (`form`, `layoff`, `shoeing`, `home_driver`, `post_position`, `weather_season`), `softmax` (`T=0.98`), segmenttikohtaiset painokertoimet (`classify_race_segment`, `get_segment_factor_weights`), Kaksari-laskenta (`compute_kaksari_value_picks`) ja suositustasot (`get_kaksari_recommendation_tier`). |
| `upset_detector.py` | Yllättäjien tunnistus (`detect_upsets`), tilastopoikkeamien koonti, V-pelien roolit (`🔒 VARMA-EHDOKAS`, `⚠️ YLIPELATTU SUOSIKKI`, `💎 IDEAMERKKI`), systeemirungon rakennus (`build_v_game_system`) ja T75-voittoluokkasuositus. |
| `web_generator.py` | Kevyt mobiiliystävällinen HTML/CSS/JS-generaattori: haitarivalikot, reaaliaikainen Veikkaus-kerrointen ja Kaksari-/V-pelikohteiden päivitys, `localStorage`-pelivalintaruudut, `Ehdotettu V-pelirunko` ja `📊 Live-seuranta & Toteutunut tuotto`. |
| `mailer.py` | Gmail-lähetys `smtplib`:llä, älykäs VIP-otsikointi (`🔥 HUIPPUKOHTEET` vs. neutraaliotsikko) sekä puhelimen ruudulle sopiva ylin huippukohdenosto. |
| `main.py` | Putken orkestrointi, avauskertoimien seuranta (`opening_odds.json`), staattinen välimuisti (`toto_odds.json`) ja live-ennustekirjanpito (`predictions_history.json` + `compute_live_tracking_stats`). |
| `backtest.py` | 365 pv historiallinen backtest `.backtest_cache/`-välimuistilla ja aikajärjestyksessä tehtävällä starttihistorian rekonstruoinnilla (`reconstruct_and_analyze_chronologically`). |
| `auto_calibrate.py` | Kuukausittainen automaattikalibrointi `predictions_history.json` → `model_weights.json` tiukalla `+/- 10 %` turvarajalla per ajo. |

### Pilviautomaatio ja reaaliaikaisuus
- **GitHub Actions** ([.github/workflows/update_ravi.yml](.github/workflows/update_ravi.yml)): Päivittää `index.html`, `toto_odds.json`, `opening_odds.json`, `trainer_comments.json` ja `predictions_history.json` tunnin välein iltapäivällä ja **20 minuutin välein** klo 17:00–21:00 Suomen aikaa, ajaa `auto_calibrate.py --monthly` kerran kuussa ja lähettää Gmail-yhteenvedon **kerran päivässä** (arkisin klo 17:00 ja lauantaisin klo 13:30).
- **Selainpäivitys (`index.html`):** Priorisoi avoimista lähdöistä seuraavaksi starttaavan lähdön (`Promise.all`), ohittaa jo päättyneet lähdöt, ei koskaan ohita myöhässä olevaa lähtöä kellonajan perusteella (tarkistaa virallisen `OPEN`-statuksen), huomioi myöhäiset poisjäännit (`POISSA`, sisäradan siirtymä ja todennäköisyyksien uudelleenskaalaus) ja hakee tarkat Kaksari-kertoimet suoraan `/pool/{poolId}/odds`-osoitteesta.

---

## 2. 365 päivän backtestin keskeiset löydökset

Historiadata haettiin viimeiseltä 365 päivältä **vain Suomen vakituisilta pää- ja maakuntaradoilta** (pienet kesä- ja paikallisradat rajattiin pois): **3 341 ajettua lähtöä** ja **34 751 aktiivista hevosta** (perustaso Top-2: **19,2 %**).

### A) Välimuistihistorian rekonstruointi & tekijäkorrelaatiot
- Koska Veikkauksen historiallinen `/runners`-rajapinta tyhjentää vanhempien kuukausien `prevStarts`-kentän, `backtest.py` rekonstruoi hevosten starttihistorian (4 386 hevosta, 32 335 starttia) aikajärjestyksessä `.backtest_cache/`-lähdöistä ilman tulevaisuustietovuotoa (`ps.date < race_date`).
- Koko vuoden Top-2-ennustevoima (`Pearson r` ja positiivisen pisteytyksen Top-2-%):
  - **Perusvire ja kunto:** `r = +0,233` | Top-2 **32,8 %** (`+13,5 %-yks.`; signaali *vahva perusvire* **39,2 %**, 1 350/3 448). Vahvin tekijä kaikissa vuodenajoissa.
  - **Kotirata ja ohjastaja:** `r = +0,181` | Top-2 **29,6 %** (`+10,4 %-yks.`).
  - **Kengitys ja varusteet:** `r = +0,161` | Top-2 **29,8 %** (`+10,6 %-yks.`). Myös `specialCart == YES` (`jenkkikärryt`) oli koko vuoden aineistossa positiivinen (**24,0 %**, `+4,8 %-yks.`), minkä vuoksi sen paino nostettiin tasolle `0.06`.
  - **Lähtörata ja lähtötapa:** `r = +0,098` | Volttilähdön juoksuradat 1, 6, 7: Top-2 **25,4 %** (`465/1 829`, `+6,2 %-yks.`).
  - **Sää ja vuodenaika:** `r = +0,079` | *vahva talvirekordi* **31,2 %**, *raskaan kelin erikoisosaaja* **26,3 %**.
- **Kotirataedun nollaus (`0.08 -> 0.00`):** 3 114 startin otannassa pelkkä kotirataetu jäi alle perustason (`16,3 %` Top-2, **`-2,9 %-yks.`**). Nollaamisen jälkeen ohjastajatilaston korrelaatio parani (`+0,167 -> +0,181`).

### B) Segmenttianalyysi: Rotu ja sarjataso (Ankkuri + Haastaja)

| Segmentti | Lähdöt | Pelisuosikki Top-2 | Kaksari-ROI (Ankkuri B) | Havainto |
|---|---:|---:|---:|---|
| **Kokeneet / Avoin (`> 25 000 €`)** | **1 392** | **61,9 %** | **`+12,4 %`** (15/190, 7,89 %) | Selvästi tuottoisin pääsegmentti. |
| ↳ *Kokeneet suomenhevoset* | *447* | *60,6 %* | ***`+39,7 %`*** (7/87, 8,05 %) | Lähtörata vaikuttaa vähän (`r=+0,039`), kunto ja kuski ratkaisevat. |
| ↳ *Kokeneet lämminveriset* | *945* | *62,5 %* | *-10,6 %* (8/103, 7,77 %) | Kengitys (`+0,180`) ja lähtörata (`+0,116`) vahvoja. |
| **Keskitaso (`3 000–25 000 €`)** | 1 453 | 61,1 % | -35,5 % (LV `-11,3 %`, SH `-77,4 %`) | Lämminverisissä neutraali/harkittava; suomenhevosissa heikko. |
| **Aloittelijat (`< 3 000 €`)** | 496 | 59,1 % | ***`-86,8 %`*** (2/92, 2,17 %) | Ankkuri + Haastaja ei toimi; ohjastaja (`r=+0,211`) ohittaa kunnon (`+0,180`). |

### C) Aloittelevien suomenhevosten syväanalyysi & Yllätys-Kaksari

Otanta: **168 lähtöä**, **1 670 hevosta** (perustaso Voitto **10,1 %**, Top-2 **20,1 %**).

1. **Erikoistuneet kuskit (min. 10 starttia segmentissä):**
   - **Teemu Okkolin:** Top-2 **50,0 %** (11/22), Voitto **31,8 %** (vs. yleinen 9,9 %, `+21,9 %-yks.`)
   - **Hannu Torvinen:** Top-2 **46,9 %** (15/32), Voitto **21,9 %** (vs. 14,1 %)
   - **Jani Ruotsalainen:** Top-2 **45,0 %** (9/20), Voitto **30,0 %** (vs. 12,5 %)
   - **Niko Riekkinen:** Top-2 **44,4 %** (8/18), Voitto **22,2 %** (vs. 5,8 %, **mediaanikerroin 12,7**)
   - **Ville Koivisto:** Top-2 **41,9 %** (13/31), Voitto **19,4 %** (vs. 9,6 %, **mediaanikerroin 14,1**)
   - **Henri Bollström:** Top-2 **40,0 %** (12/30), Voitto **23,3 %** (vs. 10,6 %)
   - **Olli Koivunen** (38,9 %), **Santtu Raitala** (37,5 %), **Tapio Perttunen** (35,5 %), **Ari Moilanen** (33,3 %), **Jere Kiveinen** (30,8 %, **med.kerroin 24,1**).
2. **Kotialue-etu spesialisteilla (`NOVICE_COLDBLOOD_HOME_REGIONS`, `+0.06` lisäbonus):**
   - Koko erikoiskuskijoukolla Top-2 oli lähes sama kotona ja vieraissa (`38,4 %` vs. `37,3 %`), mutta **voitto-% oli kotialueella selvästi korkeampi (`23,1 %` vs. `15,1 %`, `+8,0 %-yks.`)**.
   - **Teemu Okkolin:** kotialueella 58,3 % Top-2 / **50,0 %** voitto (Jokimaa 5/7, 4v) vs. muu Suomi 40,0 % / 10,0 %.
   - **Niko Riekkinen:** Itä-Suomen/Savon kotialueella **50,0 % Top-2 / 28,6 % voitto** vs. muu Suomi 25,0 % / 0,0 %.
   - **Tuomas Pakkanen (`Kuopio, Ylivieska, Joensuu, Mikkeli, Kaustinen` vs. muu Suomi):** aloittelijasuomenhevosissa kotimaisemissa **27,3 % Top-2 ja 27,3 % voitto** (3/11, mm. Ylivieska 2/3, 2v) vs. muu Suomi 22,2 % Top-2 / **0,0 % voitto** (0/9).
3. **Omavalmentaja vs. lainakuski & laukattomuus:**
   - **Lainakuski** päihitti omavalmentajan (`20,5 %` vs. `19,2 %` Top-2; kympin yllättäjissä `9,4 %` vs. `7,5 %`) → `+0.04` bonus aloittelijalähdöissä.
   - **Puhdas ravaaja (`0 %` laukka):** Joulukuun varmassa API-historiassa `44,4 %` Top-2 (4/9) vs. laukanneet `15,8 %` (6/38) → `+0.14` bonus; SH-debytanttien (`past_starts == []`) korkea voittoprosentti (`11,3 %`) huomioitiin lieventämällä debytanttisakkoa `+0.14`:lla.
4. **Yllätys-Kaksari (`Vaihtoehto Y1`):**
   - Poistamalla `>= 25 %` ankkurivaatimus ja vaatimalla alipelattavuus (`< 12 %`), ravivarmuus (`<= 25 %` laukka) sekä segmenttietu, Y1 (`P >= 2,0 %, EV >= 1,60, max 2`) tuotti aloittelijasuomenhevosissa **ROI `+73,6 %`** (4/173, **keskikerroin 75,08**) ja käänsi koko vuoden suomenhevossegmentin (1 114 lähtöä) **voitolliseksi (`+15,3 %` ROI)**.

---

## 3. Pelistrategiat ja panoshallinta

### A) Kaksari-suodatus ja lähdön suositustasot

| Lähtötyyppi / Segmentti | Strategia & Rajat | Suositustaso nettisivulla | Oletuspanos |
|---|---|---|---|
| **Kokeneet (`> 25 000 €`)** | **Ankkuri + Haastaja B:** väh. toinen `>= 25 %`, parin `P >= 10,0 %`, `EV >= 1,10`, max 2 paria | **⭐ Vahva pelikohde** | **10 €** |
| **Aloittelevat suomenhevoset** | **Yllätys-Kaksari Y1:** ei ankkuria, väh. toinen pelattu `< 12 %`, `gallop_rate <= 0.25`, kuski-/kommenttietu, `P >= 2,0 %`, `EV >= 1,60`, max 2 paria | **💣 Yllätys-Kaksari (pieni panos)** | **2 €** |
| **Lämminveriset keskitaso (`3–25k €`)** | **Ankkuri + Haastaja B** (`P >= 10 %`, `EV >= 1,10`, max 2) | **⚖️ Harkiten / Neutraali** | **2 €** |
| **Aloittelevat LV & SH keskitaso** | Historiallinen ROI vahvasti negatiivinen | **⚠️ Ohita Kaksari (käytä V-pelissä)** | **2 €** *(suositus ohittaa)* |

### B) Omien vetojen rastitus ja Live-seuranta
- Nettisivun Kaksari-rivillä on valintaruutu (**`Pelattu`**) ja valinnainen **`Panos €:`** -kenttä. Pelkkä rastitus ilman syötettä käyttää automaattisesti oletuspanosta (`10 €` vahvoissa kohteissa, `2 €` muissa).
- Valinnat tallentuvat `localStorage`-muistiin (avain `YYYY-MM-DD_Rata_L<n>_<r1>-<r2>`), varmuuskopioitavissa napista **`Vie valinnat (JSON)`**, ja sivun alareunan **`📊 Live-seuranta & Toteutunut tuotto`** -laatikko näyttää rinnakkain:
  1. **OMAT PELATUT KAKSARIT (Rastitetut):** Kohteet, osumat, ROI-% ja euromääräinen nettotulos (`+XX,XX €`).
  2. **KAIKKI SUOSITUKSET (Järjestelmä):** Kaikkien järjestelmän suosittelemien parien ROI-% sekä erittely pelkille **`⭐ Vahva pelikohde`** -lähdöille.

### C) V-pelien roolit, systeemirunko ja T75-sääntö
- **🔒 VARMA-EHDOKAS:** `Ennuste-% >= 35 %` ja `Ennuste-% >= Pelattu-% * 0,90`.
- **💎 IDEAMERKKI (Alipelattu):** `Ennuste-% >= 14 %` ja `Ennuste-% >= Pelattu-% * 1,60`.
- **⚠️ YLIPELATTU SUOSIKKI:** `Pelattu-% >= 40 %` ja `Pelattu-% - Ennuste-% >= 12 %-yks.`
- **`Ehdotettu V-pelirunko`:** Valitsee pää-V-peliin 1–2 parasta varmaa ja 2–5 merkkiä muihin kohteisiin sekä laskee rivimäärän reaaliajassa.
- **Automaattinen T75-voittoluokkasuositus:**
  - Jos kierroksella on vähintään 2 varmaehdokasta tai kärkihevosten keskiarvo `>= 34 %` → **`💡 T75-vinkki: Valitse VAIN 7 OIKEIN (2,5x voitto) – suosikkipainotteinen kierros`**.
  - Jos kierros on tasainen ja yllätysherkkä → **`💡 T75-vinkki: Pelaa KAIKKI VOITTOLUOKAT (7, 6 ja 5 oikein) – alavoitot suojaavat yllätyskierroksella`**.
- **Gmail-suodatus:** Sähköpostin otsikko erottelee välittömästi **`🔥 HUIPPUKOHTEET`** -päivät (kun kortilla on vähintään yksi `⭐ Vahva pelikohde` tai `💣 Yllätys-Kaksari` spesialistikuskilla `EV >= 1.80`) neutraaleista päivistä (`Raviraportti: Ei huippukohteita tänään`), ja nostaa huippukohteet sekä V-pelin kärjen viestin yläreunaan.
