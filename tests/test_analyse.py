from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from dtb_vejr import analyse, byg

ROD = Path(__file__).resolve().parent.parent
UTC = ZoneInfo("UTC")


@pytest.fixture
def cfg():
    return yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))


NU = datetime(2026, 11, 28, 5, 10, tzinfo=analyse.TZ)


def lav_data(cfg, kilder=("dmi", "yr", "ecmwf", "icon"), vejr=None):
    """Godt vejr overalt; vejr(kilde, region, lokal_time, dag) -> dict med ændringer."""
    data = {}
    for k in kilder:
        data[k] = {}
        for r in cfg["regioner"]:
            for i in range(len(r["punkter"])):
                serie = {}
                for dag in range(3):
                    d = NU.date() + timedelta(days=dag)
                    for h in range(24):
                        t = datetime.combine(d, time(h), analyse.TZ).astimezone(UTC)
                        v = {"temp": 8.0, "vind": 4.0, "stoed": 7.0, "regn": 0.0}
                        if vejr:
                            v.update(vejr(k, r["id"], h, dag) or {})
                        serie[t] = v
                data[k][f"{r['id']}/{i}"] = serie
    return data


def region(res, rid, dag=0):
    return next(r for r in res["regioner"] if r["id"] == rid)["dage"][dag]


def test_godt_vejr_alle_groenne(cfg):
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU)
    for r in res["regioner"]:
        o = r["dage"][0]["oversigt"]
        assert o["status"] == "groen" and o["groenne"] == 11
        assert o["enighed"] == "hoej"
    assert res["anbefalinger"][0]["tekst"].startswith("Bedst i dag")
    assert any("hele landet" in a["tekst"] for a in res["anbefalinger"])


@pytest.mark.parametrize("aendring,forventet", [
    ({"stoed": 16.0}, "roed"), ({"stoed": 13.0}, "gul"),
    ({"regn": 1.2}, "roed"), ({"regn": 0.6}, "gul"), ({"regn": 0.2}, "gul"),
    ({"temp": -1.0}, "roed"), ({"temp": 3.0}, "gul"), ({"stoed": 11.0}, "groen"),
])
def test_graenser(cfg, aendring, forventet):
    data = lav_data(cfg, vejr=lambda k, r, h, d: aendring if r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU)
    assert {t["status"] for t in region(res, "fyn")["timer"]} == {forventet}
    assert region(res, "nordjylland")["oversigt"]["status"] == "groen"


def test_arbejdsvindue_og_regn_ankomst(cfg):
    # Regn i Sydjylland fra kl. 12
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"regn": 2.0} if r == "sydjylland" and d == 0 and h >= 12 else None)
    res = analyse.analyser(cfg, data, {}, NU)
    o = region(res, "sydjylland")["oversigt"]
    assert tuple(o["vindue"]) == (6, 11)
    assert any("Regn når Sydjylland ca. kl. 12" in a["tekst"] for a in res["anbefalinger"])


def test_uenige_kilder_og_median(cfg):
    # Kun én kilde venter regn: median er tør, men enigheden falder
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"regn": 1.0} if k == "dmi" and r == "fyn" else None)
    res = analyse.analyser(cfg, data, {}, NU)
    fyn = region(res, "fyn")
    assert fyn["timer"][0]["regnrisiko"] == 25
    assert fyn["oversigt"]["enighed"] == "lav"
    assert fyn["oversigt"]["status"] == "groen"


def test_kilde_mangler(cfg):
    data = lav_data(cfg, kilder=("yr", "ecmwf", "icon"))
    res = analyse.analyser(cfg, data, {"dmi": "HTTP 503"}, NU)
    assert res["kilder_ok"] == ["ecmwf", "icon", "yr"]
    assert region(res, "fyn")["oversigt"]["kilder_n"] == 3


def test_fokus_skifter_til_i_morgen_om_eftermiddagen(cfg):
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU.replace(hour=15))
    assert res["fokusdag"] == 1
    assert res["anbefalinger"][0]["tekst"].startswith("Bedst i morgen")
    assert region(res, "fyn")["timer"][0]["forbi"] is True


def test_aendring_siden_sidst(cfg):
    forrige = analyse.kompakt(analyse.analyser(cfg, lav_data(cfg), {}, NU))
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"stoed": 17.0} if r == "fyn" and d == 0 and h >= 10 else None)
    res = analyse.analyser(cfg, data, {}, NU.replace(hour=10), forrige)
    assert any(a["tekst"].startswith("Forværret siden kl. 05:10: Fyn") for a in res["anbefalinger"])


def test_tidsplan_sommer_og_vinter(cfg):
    import yaml as _y
    wf = _y.safe_load((ROD / ".github" / "workflows" / "vejr.yml").read_text(encoding="utf-8"))
    vinter_cron, sommer_cron = [c["cron"] for c in wf[True]["schedule"]]
    vinter = datetime(2026, 12, 1, 9, 5, tzinfo=UTC)
    sommer = datetime(2026, 6, 1, 9, 5, tzinfo=UTC)
    assert byg.passer_tidsplan(cfg, vinter_cron, vinter) and not byg.passer_tidsplan(cfg, sommer_cron, vinter)
    assert byg.passer_tidsplan(cfg, sommer_cron, sommer) and not byg.passer_tidsplan(cfg, vinter_cron, sommer)


def test_naeste_opdatering(cfg):
    dk = analyse.TZ
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 2, 0, tzinfo=dk)) == "ca. kl. 05:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 5, 10, tzinfo=dk)) == "ca. kl. 08:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 11, 2, tzinfo=dk)) == "ca. kl. 11:05"
    assert byg.naeste_opdatering(cfg, datetime(2026, 12, 1, 14, 30, tzinfo=dk)) == "i morgen ca. kl. 05:05"


def test_morgenprognose_kun_i_dag():
    nu = datetime(2026, 12, 1, 9, 0, tzinfo=analyse.TZ)
    assert byg.morgen_i_dag({"genereret": "2026-12-01T04:42+01:00"}, nu)
    assert not byg.morgen_i_dag({"genereret": "2026-11-30T04:42+01:00"}, nu)
    assert not byg.morgen_i_dag(None, nu)


def test_side_bygges(cfg, tmp_path):
    byg.byg(cfg, NU, tmp_path, data=lav_data(cfg), fejl={})
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Bedst i dag" in html and "4 af 4 kilder" in html
    assert (tmp_path / "data.json").exists()
    skaerm = (tmp_path / "skaerm" / "index.html").read_text(encoding="utf-8")
    assert "Dagens ruter fra Aulum" in skaerm


def test_forloeb_tekster(cfg):
    g = cfg["graenser"]
    def timer(vaade):
        return [{"time": h, "n": 4, "regn": 1.0 if h in vaade else 0.0, "regnrisiko": 100 if h in vaade else 0}
                for h in range(6, 17)]
    assert analyse.forloeb(timer([]), g, 16) == "Tørt hele dagen"
    assert analyse.forloeb(timer(range(12, 17)), g, 16) == "Tørt til kl. 12, derefter regn"
    assert analyse.forloeb(timer(range(6, 10)), g, 16) == "Regn til kl. 10, derefter tørt"
    assert analyse.forloeb(timer([10, 11]), g, 16) == "Regn kl. 10–12, ellers tørt"
    assert analyse.forloeb(timer(range(6, 17)), g, 16) == "Regn eller byger hele dagen"


KORETIDER = {"minutter": {"vestjylland/0": 20, "vestjylland/1": 20, "vestjylland/2": 20,
                          "fyn/0": 100, "fyn/1": 100, "fyn/2": 100}}


def test_afgang_fra_basen(cfg):
    cfg["koretid_tillaeg"] = 0
    # Fyn er først tørt fra kl. 10 -> kør kl. 08:20 for at være fremme 10:00
    data = lav_data(cfg, vejr=lambda k, r, h, d: {"regn": 2.0} if r == "fyn" and h < 10 else None)
    res = analyse.analyser(cfg, data, {}, NU, koretider=KORETIDER)
    k = region(res, "fyn")["oversigt"]["koersel"]
    assert (k["afgang"], k["ankomst"], k["til"], k["type"]) == ("08:20", "10:00", "17", "groen")
    # Tæt på: fremme til arbejdsdagens start kl. 06
    k = region(res, "vestjylland")["oversigt"]["koersel"]
    assert (k["afgang"], k["ankomst"]) == ("05:40", "06:00")
    assert any("Tæt på Aulum (Vestjylland)" in a["tekst"] and "kl. 05:40" in a["tekst"] for a in res["anbefalinger"])


def test_lang_koersel_trækker_ned(cfg):
    cfg["koretid_tillaeg"] = 0
    kt = {"minutter": {f"{r['id']}/{i}": (20 if r["id"] == "vestjylland" else 300)
                       for r in cfg["regioner"] for i in range(3)}}
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU, koretider=kt)
    assert res["anbefalinger"][0]["tekst"].startswith("Bedst i dag: Vestjylland")


def test_kl_10_koersel_starter_efter_nu(cfg):
    res = analyse.analyser(cfg, lav_data(cfg), {}, NU.replace(hour=10, minute=5), koretider=KORETIDER)
    assert region(res, "vestjylland")["oversigt"]["koersel"]["afgang"] >= "10:15"
