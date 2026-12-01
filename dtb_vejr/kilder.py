"""Henter prognoser fra fire udbydere og lægger dem i ét fælles format.

Fælles format for én kilde:
    {punkt_id: {utc_time (datetime, hel time): {"temp": °C, "vind": m/s, "stoed": m/s, "regn": mm,
                                               "fugt": % RF, "dug": dugpunkt °C, "sky": skydække %}}}

"regn" er altid nedbøren i timen, der STARTER på tidspunktet (kl. 10 = 10:00-11:00).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger(__name__)

USER_AGENT = "dtb-vejr/1.0 (intern vejroversigt)"

KILDER = {
    "dmi": {"navn": "DMI", "model": "HARMONIE DINI", "kort": "DMI"},
    "yr": {"navn": "yr.no / MET Norway", "model": "MET Nordic", "kort": "yr"},
    "ecmwf": {"navn": "ECMWF", "model": "IFS 0,25°", "kort": "ECMWF"},
    "icon": {"navn": "DWD", "model": "ICON-EU", "kort": "ICON"},
}

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT


def _hent(url, params=None, forsoeg=4, pause=4.0):
    """GET med genforsøg ved 429/5xx og netværksfejl."""
    for i in range(forsoeg):
        try:
            r = _session.get(url, params=params, timeout=45)
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            if i == forsoeg - 1:
                raise
            log.warning("Fejl fra %s (%s) – prøver igen", url.split("?")[0], e)
            time.sleep(pause * (i + 1))


def _utc(s: str) -> datetime:
    s = s.replace("Z", "+00:00")
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _procent(x):
    """DMI angiver skydække som brøk (0-1); de andre i procent."""
    if x is None:
        return None
    return round(x * 100) if x <= 1.0 else round(x)


# ---------------------------------------------------------------- DMI
DMI_GENFORSOEG = 5      # i alt pr. kørsel
DMI_PAUSE = 60          # sekunder mellem genforsøg -> højst ca. 5 minutter


def hent_dmi(punkter: dict, genforsoeg: int = DMI_GENFORSOEG, pause: float = DMI_PAUSE) -> dict:
    """Henter DMI pr. målepunkt. Afviser DMI, prøves igen op til `genforsoeg` gange i alt (med `pause`
    imellem). Derefter opgives DMI resten af kørslen, og de punkter, der nåede at komme, bruges."""
    url = "https://opendataapi.dmi.dk/v1/forecastedr/collections/harmonie_dini_sf/position"
    ud, tilbage = {}, genforsoeg
    for pid, p in punkter.items():
        data = None
        while data is None:
            try:
                data = _hent(url, {
                    "coords": f"POINT({p['lon']} {p['lat']})",
                    "crs": "crs84",
                    "parameter-name": "temperature-2m,wind-speed-10m,gust-wind-speed-10m,total-precipitation,"
                                      "relative-humidity-2m,dew-point-temperature-2m,fraction-of-cloud-cover",
                    "f": "GeoJSON",
                }, forsoeg=1)
            except Exception as e:
                if tilbage == 0:
                    log.warning("DMI afviser stadig (%s) – opgiver DMI til næste kørsel (%d af %d punkter hentet).",
                                e, len(ud), len(punkter))
                    if not ud:
                        raise
                    return ud
                tilbage -= 1
                log.warning("DMI afviste %s (%s) – prøver igen om %d sek. (%d genforsøg tilbage).",
                            pid, e, pause, tilbage)
                time.sleep(pause)
        raekke = sorted(
            ((_utc(f["properties"]["step"]), f["properties"]) for f in data.get("features", [])),
            key=lambda x: x[0],
        )
        serie = {}
        forrige_akk = None
        for t, pr in raekke:
            akk = pr.get("total-precipitation")
            serie[t] = {
                "temp": round(pr["temperature-2m"] - 273.15, 1),
                "vind": round(pr["wind-speed-10m"], 1),
                "stoed": round(pr["gust-wind-speed-10m"], 1),
                "regn": None,
                "fugt": round(pr["relative-humidity-2m"]) if pr.get("relative-humidity-2m") is not None else None,
                "dug": round(pr["dew-point-temperature-2m"] - 273.15, 1) if pr.get("dew-point-temperature-2m") is not None else None,
                "sky": _procent(pr.get("fraction-of-cloud-cover")),
            }
            # Nedbør er akkumuleret fra kørslens start: differencen er timen FØR t
            if akk is not None and forrige_akk is not None:
                forrige_t = t - timedelta(hours=1)
                if forrige_t in serie:
                    serie[forrige_t]["regn"] = round(max(0.0, akk - forrige_akk), 2)
            forrige_akk = akk
        ud[pid] = {t: v for t, v in serie.items() if v["regn"] is not None}
        time.sleep(0.6)  # DMI begrænser antal kald
    return ud


# ---------------------------------------------------------------- MET Norway (yr)
def _yr_serie(timeseries: list) -> dict:
    """yr.no har timeværdier ca. 2,5 døgn frem og derefter 6-timers værdier (op til ca. 9 døgn).
    6-timers værdierne fordeles på timer: temperatur interpoleres lineært, nedbøren deles ligeligt,
    og mangler vindstød, anslås de til 1,5 x middelvinden."""
    serie = {}
    rk = [(_utc(ts["time"]), ts["data"]) for ts in timeseries]
    for i, (t, data) in enumerate(rk):
        d = data["instant"]["details"]
        vind = d.get("wind_speed")
        stoed = d.get("wind_speed_of_gust") or (round(vind * 1.5, 1) if vind is not None else None)
        felles = {"vind": vind, "stoed": stoed, "fugt": d.get("relative_humidity"),
                  "dug": d.get("dew_point_temperature"), "sky": d.get("cloud_area_fraction")}
        n1, n6 = data.get("next_1_hours"), data.get("next_6_hours")
        if n1:
            serie[t] = dict(felles, temp=d.get("air_temperature"), regn=n1["details"].get("precipitation_amount", 0.0))
        elif n6:
            t0 = d.get("air_temperature")
            nxt = rk[i + 1] if i + 1 < len(rk) else None
            t1 = nxt[1]["instant"]["details"].get("air_temperature") if nxt else t0
            timer = int((nxt[0] - t).total_seconds() // 3600) if nxt else 6
            timer = max(1, min(timer, 6))
            total = n6["details"].get("precipitation_amount", 0.0)
            regn = total / 6
            if total >= 0.5:  # regn i blokken må ikke forsvinde, når den fordeles på 6 timer
                regn = max(regn, 0.1)
            for h in range(timer):
                tt = t + timedelta(hours=h)
                if tt in serie:
                    continue
                temp = None if t0 is None or t1 is None else round(t0 + (t1 - t0) * h / timer, 1)
                serie[tt] = dict(felles, temp=temp, regn=round(regn, 2), grov=True)
    return serie


def hent_yr(punkter: dict) -> dict:
    url = "https://api.met.no/weatherapi/locationforecast/2.0/complete"
    ud = {}
    for pid, p in punkter.items():
        data = _hent(url, {"lat": round(p["lat"], 3), "lon": round(p["lon"], 3)})
        ud[pid] = _yr_serie(data["properties"]["timeseries"])
        time.sleep(0.2)
    return ud


# ---------------------------------------------------------------- Open-Meteo (ECMWF + ICON)
OM_MODELLER = {"ecmwf": "ecmwf_ifs025", "icon": "icon_eu"}


def hent_open_meteo(punkter: dict) -> dict:
    """Ét kald for alle punkter og begge modeller. Returnerer {"ecmwf": {...}, "icon": {...}}."""
    ids = list(punkter)
    data = _hent("https://api.open-meteo.com/v1/forecast", {
        "latitude": ",".join(str(punkter[i]["lat"]) for i in ids),
        "longitude": ",".join(str(punkter[i]["lon"]) for i in ids),
        "hourly": "temperature_2m,wind_speed_10m,wind_gusts_10m,precipitation,relative_humidity_2m,dew_point_2m,cloud_cover",
        "models": ",".join(OM_MODELLER.values()),
        "wind_speed_unit": "ms",
        "timezone": "GMT",
        "forecast_days": 7,   # fliserens skal kunne se imprægneringsdage et par dage frem
    })
    if isinstance(data, dict):
        data = [data]
    ud = {k: {} for k in OM_MODELLER}
    for pid, d in zip(ids, data):
        h = d["hourly"]
        tider = [_utc(t) for t in h["time"]]
        for kode, model in OM_MODELLER.items():
            temp = h.get(f"temperature_2m_{model}")
            vind = h.get(f"wind_speed_10m_{model}")
            stoed = h.get(f"wind_gusts_10m_{model}")
            regn = h.get(f"precipitation_{model}")
            fugt = h.get(f"relative_humidity_2m_{model}") or [None] * len(tider)
            dug = h.get(f"dew_point_2m_{model}") or [None] * len(tider)
            sky = h.get(f"cloud_cover_{model}") or [None] * len(tider)
            serie = {}
            for i, t in enumerate(tider[:-1]):
                # Open-Meteos nedbør gælder timen FØR tidspunktet -> brug næste værdi
                vals = (temp[i], vind[i], stoed[i], regn[i + 1])
                if any(v is None for v in vals):
                    continue
                serie[t] = {"temp": vals[0], "vind": vals[1], "stoed": vals[2], "regn": vals[3],
                            "fugt": fugt[i], "dug": dug[i], "sky": sky[i]}
            ud[kode][pid] = serie
    return ud


def hent_alle(punkter: dict, aktive: list[str] | None = None) -> tuple[dict, dict]:
    """Henter de aktive kilder (config.yaml: kilder). Returnerer (data pr. kilde, fejl pr. kilde)."""
    aktive = list(KILDER) if aktive is None else aktive
    data, fejl = {}, {}
    for kode, fn in (("dmi", hent_dmi), ("yr", hent_yr)):
        if kode not in aktive:
            continue
        try:
            data[kode] = fn(punkter)
        except Exception as e:  # en kilde må gerne fejle uden at stoppe siden
            log.error("%s fejlede: %s", kode, e)
            fejl[kode] = str(e)
    om = [k for k in OM_MODELLER if k in aktive]
    if om:
        try:
            data.update({k: v for k, v in hent_open_meteo(punkter).items() if k in om})
        except Exception as e:
            log.error("Open-Meteo fejlede: %s", e)
            for k in om:
                fejl[k] = str(e)
    # Kilder uden data tæller som fejlet
    for k in list(data):
        if not any(data[k].values()):
            fejl[k] = "ingen data"
            del data[k]
    return data, fejl
