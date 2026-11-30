# DTB Vejr

Arbejdsvejr for tagholdene i 8 landsdele (uden Bornholm). Siden samler prognoser fra fire kilder: DMI HARMONIE, yr.no/MET Norway samt ECMWF og DWD ICON via Open-Meteo.

- **Siden** opdateres automatisk hver 3. time (kl. 05, 08, 11 og 14) via GitHub Actions og ligger på GitHub Pages. Skærmvisningen til kontoret ligger under `/skaerm/`.
- **Morgenmailen** sendes ved kørslen kl. 05. Den kræver repository secrets `MAIL_FRA` og `MAIL_TIL` (flere modtagere adskilles med komma) plus adgang via Microsoft Graph (`GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET`) eller SMTP (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`).
- **Grænser, arbejdstid og målepunkter** rettes i `config.yaml`.
- **Manuel opdatering:** Gå til Actions → Vejroversigt → Run workflow. Sæt flueben i "Testmail" for at sende begge planer kun til afsenderen.
- **Opsætning af mail (én gang):** `powershell -ExecutionPolicy Bypass -File .	ools\opsaet_mail.ps1 -Afsender <afsender@domæne.dk>`. Scriptet opretter appen i Microsoft Entra, begrænser den til afsenderens postkasse og lægger værdierne i GitHub secrets.

## Lokalt

```
pip install -r requirements.txt
python -m pytest -q
python -m dtb_vejr.byg          # bygger site/index.html
```

## Sådan virker det

| Fil | Indhold |
|---|---|
| `dtb_vejr/kilder.py` | Henter hver kilde og omsætter den til samme format (temp, vind, stød, regn pr. time) |
| `dtb_vejr/analyse.py` | Median på tværs af kilder, værste punkt pr. landsdel, statusfarver, arbejdsvinduer, enighed og anbefalinger |
| `dtb_vejr/byg.py` | Bygger siden og `data.json`, som næste kørsel bruger til at finde ændringer siden sidst |
| `tools/lav_kort.py` | Laver det forenklede kort (`assets/danmark_regioner.json`) ud fra kommunegrænser. Skal kun køres igen, hvis landsdelene ændres |

Licens på data: DMI's frie data, MET Norway (CC BY 4.0) og Open-Meteo (CC BY 4.0). Open-Meteos gratis API er til ikke-kommerciel brug. Til brug i en virksomhed kræver det et betalt API-abonnement.
