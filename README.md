# Suomen Raviavustaja

Modulaarinen Python-pohjainen raviavustaja-järjestelmä Suomen raveihin. Järjestelmä hakee päivän lähtölistat, pelijakaumat ja säätiedot, laskee jokaiselle hevoselle tilastollisen menestystodennäköisyyden (`Ennuste-%`), tunnistaa alipelatut yllättäjät, luo mobiiliystävällisen interaktiivisen HTML-raportin ja lähettää tiivistelmän Gmailiin.

## Moduulirakenne

- `data_fetcher.py` – Hakee lähtölistat, historiat, kengitykset ja pelijakaumat Veikkauksen Toto-info v1 -rajapinnasta (sekä valinnaisesta JSON-tiedostosta tai sisäänrakennetusta demoaineistosta) ja hakee Open-Meteo API:sta raviradan sääennusteen sekä edellisen 24 tunnin sademäärän/lämpötilan.
- `analyzer.py` – Analyysi- ja pisteytysmoottori:
  - Perusvire ja kunto (3–5 viimeistä starttia, suhteutetut kilometriajat, laukka-alttius)
  - Tauot ja paluuhistoria (> 30 pv tauot koko urahistoriasta, voitto-/sija-% suoraan tauolta, "startti alle" -tarve)
  - Kengitys ja varusteet (muutokset edelliseen starttiin, kengityskohtainen historia, Suomen talvikenkäpakko joulu–helmikuussa)
  - Kotirataetu ja ohjastajan ratakohtainen tilasto vs. yleinen voitto-%
  - Lähtörata ja lähtötapa (autolähtö vs. tasoitusajo, volttilähdön juoksuradat 1, 6, 7, takamatkat, laukka-% voltissa)
  - Sää ja vuodenaika (raskaan/kuraisen radan vaikutus sekä talvi-/kesähevosprofiili)
- `comment_analyzer.py` – Hakee päivän ravien tallikommentit ja ennakot julkisista syötteistä ja pisteyttää ne Google Gemini API:lla (`gemini-2.5-flash`, asteikko -2..+2).
- `trainer_tracker.py` – Tallentaa arvioidut kommentit tiedostoon `trainer_comments.json`, tarkistaa toteutuneet tulokset ja laskee valmentajakohtaisen historiallisen luotettavuuden.
- `upset_detector.py` – Tunnistaa yllättäjät (esim. `Ennuste-% > 15 %` ja `Pelattu-% < 6 %` sekä vähintään 2 vahvaa positiivista signaalia tai luotettavan valmentajan `+2` kuntoarvio) ja koostaa päivän tilastopoikkeamat.
- `backtest.py` – Historiallinen backtest-työkalu menneiden ravipäivien Kaksari-osumien ja attribuuttien korrelaation analysointiin.
- `web_generator.py` – Generoi mobiiliystävällisen HTML/CSS/JS-sivun (`index.html`), jossa näkyy reaaliaikaiset Toto-peliprosentit, Voittaja- ja Kaksari-kertoimet, Harvillen Kaksari-ylikertoimet, kerroinlaskut sekä valmentajakommentit.
- `mailer.py` – Lähettää HTML- ja tekstitiivistelmän Gmailiin Pythonin `smtplib`-kirjastolla.
- `tracks.py` – Suomen raviratojen koordinaatit, ratakoodit sekä auto- ja volttilähtöjen ratapainot.
- `models.py` – Tietomallit (`dataclass`).
- `main.py` – Komentorivikäyttöliittymä ja putken orkestrointi.

## Asennus

```bash
cd ~/Desktop/ravi
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

## Gmail-ympäristömuuttujien asettaminen

Gmailin SMTP-kirjautuminen vaatii Google-tilin **App Passwordin** (sovellussalasanan), koska tavallinen salasana ei toimi kaksivaiheisen tunnistuksen kanssa:

1. Ota Google-tilillä käyttöön **Kaksivaiheinen vahvistus (2-Step Verification)**.
2. Luo sovellussalasana osoitteessa `https://myaccount.google.com/apppasswords` (valitse sovellukseksi *Mail* / *Sähköposti*).
3. Aseta seuraavat ympäristömuuttujat:
   - `GMAIL_SENDER` – Lähettäjän Gmail-osoite (esim. `oma.nimi@gmail.com`)
   - `GMAIL_APP_PASSWORD` – 16-merkkinen App Password (ilman välilyöntejä)
   - `GMAIL_RECIPIENT` – Vastaanottajan osoite (valinnainen, oletus sama kuin `GMAIL_SENDER`)
   - `GEMINI_API_KEY` – Google Gemini API -avain tallikommenttien ja ennakoiden analysointiin (`gemini-2.5-flash`)
   - `REPORT_URL` – Julkinen URL päivän nettisivulle (valinnainen, oletus `https://jmyllyka.github.io/ravi/`)

### Windows PowerShell (pysyvästi käyttäjälle)

```powershell
[Environment]::SetEnvironmentVariable("GMAIL_SENDER", "oma.nimi@gmail.com", "User")
[Environment]::SetEnvironmentVariable("GMAIL_APP_PASSWORD", "abcdabcdabcdabcd", "User")
[Environment]::SetEnvironmentVariable("GMAIL_RECIPIENT", "vastaanottaja@gmail.com", "User")
[Environment]::SetEnvironmentVariable("REPORT_URL", "https://oma-domain.fi/ravit/index.html", "User")
```

### Windows PowerShell (vain nykyiseen istuntoon)

```powershell
$env:GMAIL_SENDER = "oma.nimi@gmail.com"
$env:GMAIL_APP_PASSWORD = "abcdabcdabcdabcd"
$env:GMAIL_RECIPIENT = "vastaanottaja@gmail.com"
$env:REPORT_URL = "https://oma-domain.fi/ravit/index.html"
```

### Linux / macOS (`~/.bashrc` tai `~/.zshrc`)

```bash
export GMAIL_SENDER="oma.nimi@gmail.com"
export GMAIL_APP_PASSWORD="abcdabcdabcdabcd"
export GMAIL_RECIPIENT="vastaanottaja@gmail.com"
export REPORT_URL="https://oma-domain.fi/ravit/index.html"
```

## Käyttö

```bash
# 1. Hakee päivän ravit Veikkaukselta (varalla demo, jos suomalaisia raveja ei ole käynnissä) ja luo output/index.html:
python main.py

# 2. Suorita demotilassa tietylle radalle ja tulosta sähköpostin esikatselu:
python main.py --demo --track Vermo --dry-run-email

# 3. Suorita oikealla datalla ja lähetä Gmail-ilmoitus:
python main.py --track Teivo --send-email --report-url "https://oma-palvelin.fi/index.html"

# 4. Lue oma JSON-muotoinen lähtölista (esim. Heppa-vienti):
python main.py --input-json oma_kortti.json --output output/index.html
```

## Ajastus (esim. 1 tunti ennen ravien alkua)

Suomen arki-iltaravit alkavat tyypillisesti klo **18:00**, joten ajastus klo **17:00** tuo tuoreet kengitys-, poisjäänti-, sää- ja pelijakaumatiedot tuntia ennen ensimmäistä lähtöä. Lauantain T75-raveille (alku klo 14:30) voit lisätä toisen ajastuksen klo **13:30**.

### Windows Task Scheduler (Tehtävien ajoitus)

Avaa PowerShell ja rekisteröi päivittäinen ajoitus klo 17:00:

```powershell
$action = New-ScheduledTaskAction `
  -Execute "C:\Users\jussi\Desktop\ravi\.venv\Scripts\python.exe" `
  -Argument "C:\Users\jussi\Desktop\ravi\main.py --send-email" `
  -WorkingDirectory "C:\Users\jussi\Desktop\ravi"

$trigger = New-ScheduledTaskTrigger -Daily -At 17:00

Register-ScheduledTask `
  -TaskName "Raviavustaja_Iltaravit" `
  -Action $action `
  -Trigger $trigger `
  -Description "Hakee päivän ravitiedot ja lähettää yllättäjätiivistelmän 1 h ennen raveja."
```

### Linux / macOS (`cron`)

Avaa crontab komennolla `crontab -e` ja lisää rivi (arkisin klo 17:00 ja lauantaisin klo 13:30):

```cron
0 17 * * 1-5 cd ~/Desktop/ravi && ~/Desktop/ravi/.venv/bin/python main.py --send-email >> /tmp/raviavustaja.log 2>&1
30 13 * * 6  cd ~/Desktop/ravi && ~/Desktop/ravi/.venv/bin/python main.py --send-email >> /tmp/raviavustaja.log 2>&1
```

## Testien ajaminen

```bash
python -m unittest discover -s tests -v
```
