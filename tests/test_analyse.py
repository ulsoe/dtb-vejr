from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from dtb_vejr import analyse, byg

ROD = Path(__file__).resolve().parent.parent
UTC = ZoneInfo("UTC")

NU = datetime(2026, 11, 28, 5, 10, tzinfo=analyse.TZ)          # algebehandling + tagrender
NU_SOMMER = datetime(2026, 6, 15, 5, 10, tzinfo=analyse.TZ)    # algebehandling + maling + fliserens
NU_OKT = datetime(2026, 10, 12, 5, 10, tzinfo=analyse.TZ)      # algebehandling + fliserens
NU_NOV = datetime(2026, 11, 5, 5, 10, tzinfo=analyse.TZ)       # kun algebehandling


@pytest.fixture
def cfg():
    return yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))


def lav_data(cfg, kilder=("dmi", "yr", "ecmwf", "icon"), vejr=None, nu=NU, basis=None):
    """Godt vejr overalt; vejr(kilde, region, lokal_time, dag) -> dict med ændringer."""
    data = {}
    for k in kilder:
        data[k] = {}
        for r in cfg["regioner"]:
            for i in range(len(r["punkter"])):
                serie = {}
                for dag in range(3):
                    d = nu.date() + timedelta(days=dag)
                    for h in range(24):
                        t = datetime.combine(d, time(h), analyse.TZ).astimezone(UTC)
                        v = {"temp": 8.0, "vind": 4.0, "stoed": 7.0, "regn": 0.0, "fugt": 60, "dug": 1.0}
                        v.update(basis or {})
                        if vejr:
                            v.update(vejr(k, r["id"], h, dag) or {})
                        serie[t] = v
                data[k][f"{r['id']}/{i}"] = serie
    return data


def region(res, rid, dag=0, ydelse="algebehandling"):
    return next(r for r in res["regioner"] if r["id"] == rid)["dage"][dag]["y"][ydelse]


def statusser(res, rid, ydelse="algebehandling", dag=0):
    return [t["status"] for t in region(res, rid, dag, ydelse)["timer"]]


# ---------------------------------------------------------------- sæsoner
def test_saesoner(cfg):
    assert analyse.aktive_ydelser(cfg, date(2026, 11, 28)) == ["algebehandling", "tagrender"]
    assert analyse.aktive_ydelser(cfg, date(2026, 6, 15)) == ["algebehandling", "maling", "fliserens"]
    assert analyse.aktive_ydelser(cfg, date(2026, 10, 12)) == ["algebehandling", "fliserens"]
    assert analyse.aktive_ydelser(cfg, date(2026, 11, 5)) == ["algebehandling"]
    assert analyse.aktive_ydelser(cfg, date(2026, 3, 1)) == ["algebehandling", "fliserens"]
    assert list(cfg["ydelser"]) == ["algebehandling", "maling", "fliserens", "tagrender"]  # fanernes rækkefølge


def test_godt_vejr_alle_groenne(cfg):
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU)
    for r in res["regioner"]:
        for y in ("tagrender", "algebehandling"):
            o = r["dage"][0]["y"][y]["oversigt"]
            assert o["status"] == "groen" and o["groenne"] == 11
    tekster = [a["tekst"] for a in res["anbefalinger"]]
    assert tekster[0].startswith("Algebehandling: bedst i")
    assert "Rensning af tagrender: kan køres overalt i dag." in tekster
    # Ydelser uden for sæson beregnes også, men kommer ikke med i planen
    assert not res["regioner"][0]["dage"][0]["y"]["maling"]["i_saeson"]
    assert not any(t.startswith(("Maledag", "Ingen maledag", "Fliserensning")) for t in tekster)


# ---------------------------------------------------------------- algebehandling
@pytest.mark.parametrize("aendring,forventet", [
    ({"stoed": 17.0}, "roed"), ({"stoed": 13.0}, "gul"), ({"stoed": 11.0}, "groen"),
    ({"regn": 0.6}, "roed"), ({"regn": 0.2}, "gul"),
    ({"temp": -1.0}, "roed"),
    ({"temp": 2.0}, "groen"),   # få plusgrader uden nattefrost er fint
])
def test_algebehandling_graenser(cfg, aendring, forventet):
    data = lav_data(cfg, vejr=lambda k, r, h, d: aendring if r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU)
    assert set(statusser(res, "fyn")) == {forventet}
    assert region(res, "nordjylland")["oversigt"]["status"] == "groen"


def test_lille_regnrisiko_er_ok(cfg):
    # Én kilde venter 0,2 mm – under regn_chance (0,3), og medianen er tør
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"regn": 0.2} if k == "dmi" and r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU)
    assert set(statusser(res, "fyn")) == {"groen"}


def test_regn_kort_efter_behandling(cfg):
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"regn": 1.0} if r == "fyn" and d == 0 and h >= 14 else None)
    res = analyse.analyser(cfg, data, {}, NU)
    t = {x["time"]: x for x in region(res, "fyn")["timer"]}
    assert t[12]["status"] == "groen"
    assert t[13]["status"] == "gul" and "regn_snart" in t[13]["aarsager"]
    assert t[14]["status"] == "roed"


# ---------------------------------------------------------------- nattefrost
def frostdag(nat, dag_fra_6, varm_fra, varm):
    def f(k, r, h, d):
        if r != "fyn" or d != 0:
            return None
        if h < 6:
            return {"temp": nat}
        return {"temp": varm if h >= varm_fra else dag_fra_6}
    return f


def test_haard_nattefrost_roed_til_toet(cfg):
    data = lav_data(cfg, vejr=frostdag(-4.0, 3.0, 11, 6.0))
    res = analyse.analyser(cfg, data, {}, NU)
    t = {x["time"]: x["status"] for x in region(res, "fyn")["timer"]}
    assert t[6] == t[10] == "roed" and t[11] == "groen"
    fyn = next(r for r in res["regioner"] if r["id"] == "fyn")
    frost = fyn["dage"][0]["frost"]
    assert frost["niveau"] == "haard" and frost["toe_kl"] == 11
    assert any("Hård nattefrost i Fyn" in a["tekst"] and "kl. 11" in a["tekst"] for a in res["anbefalinger"])
    # Tagrender: tøet efter 3 timer i træk over frysepunktet (kl. 06, 07, 08)
    t_tr = {x["time"]: x["status"] for x in region(res, "fyn", ydelse="tagrender")["timer"]}
    assert t_tr[6] == t_tr[7] == "roed" and t_tr[8] == "groen"
    assert any("Rensning af tagrender: kan køres overalt i dag, men først fra ca. kl. 08 i Fyn" in a["tekst"]
               for a in res["anbefalinger"])


def test_let_nattefrost_gul_til_toet(cfg):
    data = lav_data(cfg, vejr=frostdag(-1.0, 1.5, 10, 3.0))
    res = analyse.analyser(cfg, data, {}, NU)
    t = {x["time"]: x["status"] for x in region(res, "fyn")["timer"]}
    assert t[6] == "gul" and t[10] == "groen"


# ---------------------------------------------------------------- frost på taget (plusgrader i luften)
def klar_nat(temp_nat, sky=0, vind=1.0, dag_fra=10, dag_temp=4.0):
    """Fyn i dag: klar, stille nat med plusgrader; fra dag_fra er det varmere."""
    def f(k, r, h, d):
        if r != "fyn" or d != 0:
            return None
        if h >= dag_fra:
            return {"temp": dag_temp, "sky": sky, "vind": vind, "stoed": vind * 1.5}
        return {"temp": temp_nat, "sky": sky, "vind": vind, "stoed": vind * 1.5}
    return f


def test_solopgang_aulum():
    op, ned = analyse.sol_op_ned(date(2026, 12, 15), 56.265, 8.787)
    assert 8.5 < op < 8.9 and 15.5 < ned < 15.9


def test_rim_paa_tag_ved_plusgrader(cfg):
    # +2,5 °C, klar himmel og 1 m/s: taget ca. −1,5 °C → gul, til taget er tøet
    res = analyse.analyser(cfg, lav_data(cfg, vejr=klar_nat(2.5)), {}, NU)
    t = {x["time"]: x for x in region(res, "fyn")["timer"]}
    assert t[6]["status"] == "gul" and "tagfrost" in t[6]["aarsager"] and t[6]["tag"] < 0
    assert t[10]["status"] == "gul"            # tør op: taget skal have været over 0 °C i 2 timer
    assert t[11]["status"] == "groen" and t[11]["toe"]
    frost = next(r for r in res["regioner"] if r["id"] == "fyn")["dage"][0]["frost"]
    assert frost["niveau"] == "let" and frost["kun_tag"] and frost["rim"] and frost["toe_kl"] == 11
    assert any("Rim på tagene i Fyn" in a["tekst"] and "kl. 11" in a["tekst"] for a in res["anbefalinger"])


@pytest.mark.parametrize("ekstra", [{"sky": 100}, {"vind": 7.0}])
def test_ingen_tagfrost_ved_skyer_eller_vind(cfg, ekstra):
    res = analyse.analyser(cfg, lav_data(cfg, vejr=klar_nat(2.5, **ekstra)), {}, NU)
    assert set(statusser(res, "fyn")) == {"groen"}
    assert next(r for r in res["regioner"] if r["id"] == "fyn")["dage"][0]["frost"]["niveau"] is None


def test_haard_frost_paa_tag_er_roed(cfg):
    # +1 °C, klar og stille: taget ca. −3 °C → rødt
    res = analyse.analyser(cfg, lav_data(cfg, vejr=klar_nat(1.0)), {}, NU)
    t = {x["time"]: x for x in region(res, "fyn")["timer"]}
    assert t[6]["status"] == "roed" and "tagfrost" in t[6]["aarsager"]


def test_toe_udebliver_naar_luften_bliver_kold(cfg):
    # Rim i nat, og luften når aldrig 2 °C: taget regnes ikke for tøet, og hele dagen er gul
    res = analyse.analyser(cfg, lav_data(cfg, vejr=klar_nat(2.5, dag_temp=1.5)), {}, NU)
    frost = next(r for r in res["regioner"] if r["id"] == "fyn")["dage"][0]["frost"]
    assert frost["niveau"] == "let" and frost["toe_kl"] is None
    assert {t["status"] for t in region(res, "fyn")["timer"] if t["time"] <= 13} == {"gul"}
    # ved solnedgang køler taget af igen (1,5 °C, klar himmel → ca. −2,5 °C på taget)
    assert region(res, "fyn")["timer"][-1]["status"] == "roed"
    assert "tør ikke rigtigt op" in analyse.frost_tekst(frost)


# ---------------------------------------------------------------- tagrender
@pytest.mark.parametrize("aendring,forventet", [
    ({"regn": 4.0}, "groen"), ({"temp": 1.0, "regn": 2.0}, "groen"),   # regn og kulde stopper ikke tagrender
    ({"stoed": 18.0}, "gul"), ({"stoed": 23.0}, "roed"), ({"temp": -0.5}, "roed"),
])
def test_tagrender_graenser(cfg, aendring, forventet):
    data = lav_data(cfg, vejr=lambda k, r, h, d: aendring if r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU)
    assert set(statusser(res, "fyn", "tagrender")) == {forventet}


# ---------------------------------------------------------------- maling
SOMMER = {"temp": 18.0, "fugt": 60, "dug": 8.0}


def test_maledag(cfg):
    res = analyse.analyser(cfg, lav_data(cfg, nu=NU_SOMMER, basis=SOMMER), {}, NU_SOMMER)
    o = region(res, "fyn", ydelse="maling")["oversigt"]
    assert o["maledag"] and o["status"] == "groen"
    # Algebehandling er stadig hovedsagen; maling nævnes som bemærkning om malervejr
    assert res["anbefalinger"][0]["tekst"].startswith("Algebehandling: bedst i")
    assert any(a["tekst"].startswith("Malervejr på vej: i dag–") for a in res["anbefalinger"])


@pytest.mark.parametrize("aendring,maledag,status", [
    ({"temp": 13.0}, True, "gul"),       # 12-14 °C: maledag med forbehold
    ({"temp": 11.0}, False, "roed"),     # for koldt
    ({"fugt": 85}, True, "gul"),         # fugtigt
    ({"fugt": 95}, False, "roed"),
])
def test_maling_graenser(cfg, aendring, maledag, status):
    data = lav_data(cfg, nu=NU_SOMMER, basis=SOMMER, vejr=lambda k, r, h, d: aendring if r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU_SOMMER)
    o = region(res, "fyn", ydelse="maling")["oversigt"]
    assert (o["maledag"], o["status"]) == (maledag, status)


def test_maling_skal_holde_toert_til_aften(cfg):
    data = lav_data(cfg, nu=NU_SOMMER, basis=SOMMER,
                    vejr=lambda k, r, h, d: {"regn": 1.0} if r == "fyn" and d == 0 and h == 18 else None)
    res = analyse.analyser(cfg, data, {}, NU_SOMMER)
    assert not region(res, "fyn", ydelse="maling")["oversigt"]["maledag"]
    assert region(res, "oestjylland", ydelse="maling")["oversigt"]["maledag"]


def test_maling_lille_risiko_for_lidt_regn_tages_med(cfg):
    data = lav_data(cfg, nu=NU_SOMMER, basis=SOMMER,
                    vejr=lambda k, r, h, d: {"regn": 0.1} if k == "dmi" and r == "fyn" and h == 12 else None)
    res = analyse.analyser(cfg, data, {}, NU_SOMMER)
    o = region(res, "fyn", ydelse="maling")
    assert o["oversigt"]["maledag"]
    assert {t["time"]: t["status"] for t in o["timer"]}[12] == "gul"


def test_ingen_malervejr_ingen_bemaerkning(cfg):
    res = analyse.analyser(cfg, lav_data(cfg, nu=NU_SOMMER, basis={"temp": 10.0}), {}, NU_SOMMER)
    assert res["anbefalinger"][0]["tekst"].startswith("Algebehandling: bedst i")
    assert not any("Malervejr" in a["tekst"] or "maledag" in a["tekst"].lower() for a in res["anbefalinger"])


def test_en_enkelt_maledag_giver_ingen_bemaerkning(cfg):
    # Kun i dag er varm nok
    data = lav_data(cfg, nu=NU_SOMMER, basis=SOMMER, vejr=lambda k, r, h, d: {"temp": 10.0} if d > 0 else None)
    res = analyse.analyser(cfg, data, {}, NU_SOMMER)
    assert not any(a["tekst"].startswith("Malervejr") for a in res["anbefalinger"])


# ---------------------------------------------------------------- generelt
def test_dmi_opgiver_efter_5_genforsoeg(monkeypatch):
    from dtb_vejr import kilder
    kald = []

    def falsk_hent(url, params=None, forsoeg=4, pause=4.0):
        kald.append(params["coords"])
        if len(kald) == 1:
            return {"features": []}          # første punkt lykkes
        raise kilder.requests.HTTPError("HTTP 429")
    monkeypatch.setattr(kilder, "_hent", falsk_hent)
    monkeypatch.setattr(kilder.time, "sleep", lambda s: None)
    punkter = {f"p{i}": {"lat": 56, "lon": 9 + i / 10} for i in range(5)}
    ud = kilder.hent_dmi(punkter)
    assert list(ud) == ["p0"] and len(kald) == 1 + 1 + 5   # 1 ok, 1 afvist + 5 genforsøg, så stop


def test_uenige_kilder(cfg):
    data = lav_data(cfg, nu=NU_OKT, vejr=lambda k, r, h, d: {"regn": 1.0} if k == "dmi" and r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU_OKT)
    fyn = region(res, "fyn")
    assert fyn["timer"][0]["regnrisiko"] == 25
    assert fyn["oversigt"]["enighed"] == "lav"


def test_kilde_mangler(cfg):
    res = analyse.analyser(cfg, lav_data(cfg, kilder=("yr", "ecmwf", "icon")), {"dmi": "HTTP 503"}, NU)
    assert res["kilder_ok"] == ["ecmwf", "icon", "yr"]
    assert region(res, "fyn")["oversigt"]["kilder_n"] == 3


def test_fokus_skifter_til_i_morgen_om_eftermiddagen(cfg):
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU.replace(hour=15))
    assert res["fokusdag"] == 1
    assert region(res, "fyn")["timer"][0]["forbi"] is True


def test_aendring_siden_sidst(cfg):
    forrige = analyse.kompakt(analyse.analyser(cfg, lav_data(cfg), {}, NU))
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"stoed": 17.0} if r == "fyn" and d == 0 and h >= 10 else None)
    res = analyse.analyser(cfg, data, {}, NU.replace(hour=10), forrige)
    assert any(a["tekst"].startswith("Forværret siden kl. 05:10: Fyn") for a in res["anbefalinger"])


def test_regn_ankomst(cfg):
    data = lav_data(cfg, nu=NU_OKT, vejr=lambda k, r, h, d: {"regn": 2.0} if r == "sydjylland" and d == 0 and h >= 12 else None)
    res = analyse.analyser(cfg, data, {}, NU_OKT)
    assert any("Regn når Sydjylland ca. kl. 12" in a["tekst"] for a in res["anbefalinger"])


def test_forloeb_tekster():
    def timer(vaade):
        return [{"time": h, "n": 4, "regn": 1.0 if h in vaade else 0.0,
                 "regn_kilder": [1.0] * 4 if h in vaade else [0.0] * 4} for h in range(6, 17)]
    assert analyse.forloeb(timer([])) == "Tørt hele dagen"
    assert analyse.forloeb(timer(range(12, 17))) == "Tørt til kl. 12, derefter regn"
    assert analyse.forloeb(timer(range(6, 10))) == "Regn til kl. 10, derefter tørt"
    assert analyse.forloeb(timer([10, 11])) == "Regn kl. 10–12, ellers tørt"
    assert analyse.forloeb(timer(range(6, 17))) == "Regn eller byger hele dagen"


# ---------------------------------------------------------------- kørsel fra basen
KORETIDER = {"minutter": {"vestjylland/0": 20, "vestjylland/1": 20, "vestjylland/2": 20,
                          "fyn/0": 100, "fyn/1": 100, "fyn/2": 100}}


def test_afgang_fra_basen(cfg):
    cfg["koretid_tillaeg"] = 0
    data = lav_data(cfg, nu=NU_OKT, vejr=lambda k, r, h, d: {"regn": 2.0} if r == "fyn" and h < 10 else None)
    res = analyse.analyser(cfg, data, {}, NU_OKT, koretider=KORETIDER)
    k = region(res, "fyn")["oversigt"]["koersel"]
    assert (k["afgang"], k["ankomst"], k["til"], k["type"]) == ("08:20", "10:00", "17", "groen")
    k = region(res, "vestjylland")["oversigt"]["koersel"]
    assert (k["afgang"], k["ankomst"]) == ("06:00", "06:20")  # tidligste afgang kl. 06


def test_lang_koersel_traekker_ned(cfg):
    cfg["koretid_tillaeg"] = 0
    kt = {"minutter": {f"{r['id']}/{i}": (20 if r["id"] == "vestjylland" else 300)
                       for r in cfg["regioner"] for i in range(3)}}
    res = analyse.analyser(cfg, lav_data(cfg, nu=NU_NOV), {}, NU_NOV, koretider=kt)
    assert res["anbefalinger"][0]["tekst"].startswith("Algebehandling: bedst i Vestjylland")


def test_kl_10_koersel_starter_efter_nu(cfg):
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU.replace(hour=10, minute=5), koretider=KORETIDER)
    assert region(res, "vestjylland")["oversigt"]["koersel"]["afgang"] >= "10:15"


# ---------------------------------------------------------------- tidsplan, mail, side
def test_tidsplan_sommer_og_vinter(cfg):
    wf = yaml.safe_load((ROD / ".github" / "workflows" / "vejr.yml").read_text(encoding="utf-8"))
    vinter_cron, sommer_cron = [c["cron"] for c in wf[True]["schedule"]]
    vinter = datetime(2026, 12, 1, 10, 5, tzinfo=UTC)   # kl. 11:05 dansk tid
    sommer = datetime(2026, 6, 1, 9, 5, tzinfo=UTC)    # kl. 11:05 dansk tid
    assert byg.passer_tidsplan(cfg, vinter_cron, vinter) and not byg.passer_tidsplan(cfg, sommer_cron, vinter)
    assert byg.passer_tidsplan(cfg, sommer_cron, sommer) and not byg.passer_tidsplan(cfg, vinter_cron, sommer)


def test_naeste_opdatering(cfg):
    dk = analyse.TZ
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 2, 0, tzinfo=dk)) == "ca. kl. 05:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 5, 10, tzinfo=dk)) == "ca. kl. 08:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 11, 2, tzinfo=dk)) == "ca. kl. 12:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 10, 58, tzinfo=dk)) == "ca. kl. 11:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 14, 30, tzinfo=dk)) == "i morgen ca. kl. 05:05"


def test_morgenprognose_kun_i_dag():
    nu = datetime(2026, 12, 1, 9, 0, tzinfo=analyse.TZ)
    assert byg.morgen_i_dag({"genereret": "2026-12-01T04:42+01:00"}, nu)
    assert not byg.morgen_i_dag({"genereret": "2026-11-30T04:42+01:00"}, nu)
    assert not byg.morgen_i_dag(None, nu)


def test_side_og_mails_bygges(cfg, tmp_path):
    cfg["base"]["navn"] = "Aulum"
    res = byg.byg(cfg, NU.replace(hour=11), tmp_path, data=lav_data(cfg), fejl={})
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Algebehandling: bedst i" in html and "af 2 kilder" in html
    faner = [html.index(f'<button role="tab" data-y="{y}"') for y in ("algebehandling", "maling", "fliserens", "tagrender")]
    assert faner == sorted(faner)  # fast rækkefølge
    assert "Uden for sæson" in html
    skaerm = (tmp_path / "skaerm" / "index.html").read_text(encoding="utf-8")
    assert 'id="v1"' in skaerm and 'id="v2"' in skaerm and "Time for time" in skaerm and "I MORGEN" in skaerm
    imorgen = byg.mail_udgave(res, cfg, 1)
    mail = byg.miljoe().get_template("mail.html.j2").render(**imorgen["_ctx"])
    assert "Plan for i morgen" in mail and "Algebehandling – ruter" in mail and "Rensning af tagrender" in mail
    assert imorgen["anbefalinger"][0]["tekst"].startswith("Algebehandling: bedst i")


# ---------------------------------------------------------------- fliserens
def test_fliserens_med_toer_soldag_bagefter(cfg):
    sol = {"sky": 30, "temp": 14.0}
    res = analyse.analyser(cfg, lav_data(cfg, nu=NU_OKT, basis=sol), {}, NU_OKT)
    o = region(res, "fyn", ydelse="fliserens")["oversigt"]
    assert o["status"] == "groen" and o["impregnering"]["niveau"] == "god" and o["impregnering"]["dage_efter"] == 1
    assert any(a["tekst"].startswith("Fliserensning: rens i dag i") and "i morgen" in a["tekst"] for a in res["anbefalinger"])


def test_fliserens_i_regnvejr_er_ok_hvis_toert_senere(cfg):
    # Regn i dag og i morgen formiddag, så tørt fra i morgen kl. 12 og hele dag 2
    def vejr(k, r, h, d):
        if r == "fyn" and (d == 0 or (d == 1 and h < 12)):
            return {"regn": 1.5}
    res = analyse.analyser(cfg, lav_data(cfg, nu=NU_OKT, basis={"sky": 30, "temp": 14.0}, vejr=vejr), {}, NU_OKT)
    o = region(res, "fyn", ydelse="fliserens")["oversigt"]
    assert o["status"] == "groen" and o["impregnering"]["dage_efter"] == 2  # i morgen er fliserne ikke tørre nok


def test_fliserens_ingen_imprægneringsdag(cfg):
    regn = lambda k, r, h, d: {"regn": 1.5} if r == "fyn" else None
    data = lav_data(cfg, nu=NU_OKT, basis={"sky": 30, "temp": 14.0}, vejr=regn)
    for k in data:  # forlæng regnen til alle 7 dage
        for pid, serie in data[k].items():
            if pid.startswith("fyn/"):
                for i in range(3, 7):
                    for h in range(24):
                        t = datetime.combine(NU_OKT.date() + timedelta(days=i), time(h), analyse.TZ).astimezone(UTC)
                        serie[t] = {"temp": 14.0, "vind": 4, "stoed": 7, "regn": 1.5, "fugt": 90, "dug": 12, "sky": 100}
    res = analyse.analyser(cfg, data, {}, NU_OKT)
    o = region(res, "fyn", ydelse="fliserens")["oversigt"]
    assert o["status"] == "roed" and o["hovedaarsag"] == "ingen_imp"


def test_fliserens_overskyet_og_koldt_er_mulig(cfg):
    res = analyse.analyser(cfg, lav_data(cfg, nu=NU_OKT, basis={"sky": 95, "temp": 7.0}), {}, NU_OKT)
    o = region(res, "fyn", ydelse="fliserens")["oversigt"]
    assert o["status"] == "gul" and o["impregnering"]["niveau"] == "mulig"


def test_testmail_kun_til_afsender(cfg, tmp_path, monkeypatch):
    from dtb_vejr import kilder, mail
    sendt = []
    monkeypatch.setattr(kilder, "hent_alle", lambda p, aktive=None: (lab, {}))
    lab = lav_data(cfg)
    monkeypatch.setattr(byg, "hent_json", lambda url, navn: None)
    monkeypatch.setattr(mail, "_send_graph", lambda fra, til, emne, html: sendt.append((fra, til, emne)))
    monkeypatch.delenv("MAIL_TEST_TIL", raising=False)
    for k, v in {"MAIL_FRA": "afsender@eksempel.dk", "MAIL_TIL": "a@eksempel.dk,b@eksempel.dk",
                 "GRAPH_TENANT_ID": "t", "GRAPH_CLIENT_ID": "c", "GRAPH_CLIENT_SECRET": "s"}.items():
        monkeypatch.setenv(k, v)
    byg.main(["--ud", str(tmp_path), "--testmail"])
    assert len(sendt) == 2
    assert all(til == ["afsender@eksempel.dk"] and emne.startswith("[TEST]") for _, til, emne in sendt)
    assert "plan for i morgen" in sendt[1][2]
    assert (tmp_path / "mail.json").read_text() == "{}"  # testmails tæller ikke som sendt


def test_smtp_bruges_uden_graph(cfg, monkeypatch):
    from dtb_vejr import mail
    sendt = []
    monkeypatch.setattr(mail, "_send_smtp", lambda fra, til, emne, html, tekst: sendt.append((fra, til)))
    for k in ("GRAPH_TENANT_ID", "GRAPH_CLIENT_ID", "GRAPH_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    for k, v in {"MAIL_FRA": "x@gmail.com", "MAIL_TIL": "a@eksempel.dk", "SMTP_HOST": "smtp.gmail.com",
                 "SMTP_USER": "x@gmail.com", "SMTP_PASS": "kode"}.items():
        monkeypatch.setenv(k, v)
    res = byg.byg(cfg, NU, __import__("pathlib").Path(__import__("tempfile").mkdtemp()), data=lav_data(cfg), fejl={})
    assert mail.send(byg.mail_udgave(res, cfg, 0), cfg, byg.miljoe())
    assert sendt == [("x@gmail.com", ["a@eksempel.dk"])]


def test_for_sen_kørsel_springes_over(cfg):
    wf = yaml.safe_load((ROD / ".github" / "workflows" / "vejr.yml").read_text(encoding="utf-8"))
    vinter_cron = wf[True]["schedule"][0]["cron"]
    assert byg.passer_tidsplan(cfg, vinter_cron, datetime(2026, 12, 1, 11, 20, tzinfo=analyse.TZ))
    assert not byg.passer_tidsplan(cfg, vinter_cron, datetime(2026, 12, 2, 0, 58, tzinfo=analyse.TZ))


def test_planlaegger():
    from dtb_vejr import planlaegger
    tz = analyse.TZ
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 1, 10, 30, tzinfo=tz))
    assert p["koer"] and p["sov"] == 30 * 60 and p["naeste"].hour == 11
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 1, 11, 0, 30, tzinfo=tz))  # lige efter start
    assert p["naeste"].hour == 12
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 1, 14, 5, tzinfo=tz))      # natten deles op
    assert not p["koer"] and p["naeste"].day == 2 and p["naeste"].hour == 5
    # 4.12: reserven startede 07:59:02 – kl. 08 må ikke springes over
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 4, 7, 59, 2, tzinfo=tz))
    assert p["koer"] and p["naeste"].hour == 8 and p["sov"] == 58


def test_planlaegger_indhenter_misset_tidspunkt():
    from dtb_vejr import planlaegger
    tz = analyse.TZ
    kl05 = datetime(2026, 12, 4, 5, 0, 5, tzinfo=tz)
    # kl. 08 er ikke kørt, og klokken er 08:25 → start nu
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 4, 8, 25, tzinfo=tz), seneste=kl05)
    assert p["koer"] and p["sov"] == 0 and p["naeste"].hour == 8
    # kl. 08 er kørt → vent på kl. 11
    kl08 = datetime(2026, 12, 4, 8, 0, 3, tzinfo=tz)
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 4, 8, 25, tzinfo=tz), seneste=kl08)
    assert p["naeste"].hour == 11 and p["sov"] > 0
    # lige efter kl. 08 (efterfølgeren) – kørslen er måske ikke registreret endnu → ingen indhentning
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 4, 8, 0, 40, tzinfo=tz), seneste=kl05)
    assert p["naeste"].hour == 11
    # for sent til at indhente (over 90 min)
    p = planlaegger.plan([5, 8, 11, 12, 14], datetime(2026, 12, 4, 9, 45, tzinfo=tz), seneste=kl05)
    assert p["naeste"].hour == 11


@pytest.mark.parametrize("nu,morgen,middag", [
    (datetime(2026, 12, 3, 5, 2, tzinfo=analyse.TZ), True, False),    # torsdag kl. 05
    (datetime(2026, 12, 3, 12, 2, tzinfo=analyse.TZ), False, True),   # torsdag kl. 12
    (datetime(2026, 12, 4, 5, 2, tzinfo=analyse.TZ), True, False),    # fredag kl. 05
    (datetime(2026, 12, 4, 12, 2, tzinfo=analyse.TZ), False, False),  # fredag kl. 12: lørdag er fri
    (datetime(2026, 12, 5, 5, 2, tzinfo=analyse.TZ), False, False),   # lørdag
    (datetime(2026, 12, 6, 12, 2, tzinfo=analyse.TZ), False, False),  # søndag
])
def test_ingen_mails_i_weekenden(cfg, tmp_path, monkeypatch, nu, morgen, middag):
    from dtb_vejr import mail
    sendt = []
    monkeypatch.setattr(byg, "laes_cfg", lambda: cfg)
    monkeypatch.setattr(byg, "hent_json", lambda url, navn: None)
    original = byg.byg
    monkeypatch.setattr(byg, "byg", lambda c, n, ud, **kw: original(c, n, ud, data=lav_data(c, nu=n), fejl={}, **kw))
    monkeypatch.setattr(mail, "send", lambda res, cfg, env, emne_start="": sendt.append(emne_start) or True)
    monkeypatch.setattr(byg, "mail_udgave", lambda res, cfg, i, forrige=None: res)

    class Ur(datetime):
        @classmethod
        def now(cls, tz=None):
            return nu
    monkeypatch.setattr(byg, "datetime", Ur)
    byg.main(["--ud", str(tmp_path), "--planlagt"])
    assert any(e == "DTB Vejr" for e in sendt) == morgen
    assert any("i morgen" in e for e in sendt) == middag


def test_dag_med_delvis_prognose_bliver_ikke_roed(cfg):
    data = lav_data(cfg, nu=NU_NOV)
    for k in data:  # fjern dag 2 fra kl. 10
        for serie in data[k].values():
            for t in list(serie):
                lokal = t.astimezone(analyse.TZ)
                if lokal.date() == NU_NOV.date() + timedelta(days=2) and lokal.hour >= 10:
                    del serie[t]
    res = analyse.analyser(cfg, data, {}, NU_NOV)
    o = region(res, "fyn", dag=2)["oversigt"]
    assert o["status"] == "groen" and o["delvis"]


def test_hovedstaden_anbefales_sjaeldent(cfg):
    # Lige godt vejr overalt (og lidt bedre i Hovedstaden): Hovedstaden skal ikke anbefales
    data = lav_data(cfg, nu=NU_NOV, vejr=lambda k, r, h, d: {"stoed": 5.0} if r == "hovedstaden" else None)
    res = analyse.analyser(cfg, data, {}, NU_NOV)
    tekster = " ".join(a["tekst"] for a in res["anbefalinger"])
    assert "Hovedstaden" not in tekster
    # ...men er alt andet rødt, er Hovedstaden stadig den bedste mulighed
    data = lav_data(cfg, nu=NU_NOV, vejr=lambda k, r, h, d: None if r == "hovedstaden" else {"regn": 2.0})
    res = analyse.analyser(cfg, data, {}, NU_NOV)
    assert res["anbefalinger"][0]["tekst"].startswith("Algebehandling: bedst i Hovedstaden")


def test_afsendernavn_og_headers(monkeypatch):
    from unittest import mock
    from dtb_vejr import mail
    for k, v in {"SMTP_HOST": "x", "SMTP_USER": "u", "SMTP_PASS": "p"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MAIL_NAVN", raising=False)
    with mock.patch("smtplib.SMTP") as smtp:
        mail._send_smtp("faktura.dtb@gmail.com", ["a@eksempel.dk"], "Emne", "<p>x</p>", "x")
    m = smtp.return_value.__enter__.return_value.send_message.call_args[0][0]
    assert m["From"] == "DTB Vejr <faktura.dtb@gmail.com>" and m["Date"] and m["Message-ID"]
