"""Lægger kilderne sammen, vurderer hver ydelse time for time og laver dagens plan.

Ydelser (config.yaml: ydelser/saesoner):
- algebehandling: må ikke regne under behandlingen (vådt tag er ok), ingen frost / tøet efter nattefrost
- tagrender: kan køres, når det ikke fryser og er tøet efter nattefrost; kun kraftig regn generer
- maling: tørt hele dagen, mindst 14 °C, lav luftfugtighed og over dugpunktet
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Copenhagen")
UTC = ZoneInfo("UTC")
UGEDAGE = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MAANEDER = ["jan.", "feb.", "marts", "april", "maj", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "dec."]
GROEN, GUL, ROED = "groen", "gul", "roed"
AARSAG = {"vind": "hård blæst", "regn": "regn", "frost": "frost", "nattefrost": "nattefrost, der ikke er tøet",
          "tagfrost": "frost/rim på taget",
          "kulde": "for koldt", "fugt": "for fugtigt", "regn_snart": "regn kort efter behandling",
          "ingen_imp": "ingen tør dag til imprægnering"}


# ---------------------------------------------------------------- hjælpere
def laengste(timer: list[dict], ok) -> tuple[int, int] | None:
    """Længste sammenhængende periode (første time, sidste time inkl.) hvor ok(time) er sand."""
    bedst, start = None, None
    for i, t in enumerate(timer + [None]):
        if t is not None and ok(t):
            start = i if start is None else start
        elif start is not None:
            if bedst is None or (i - start) > (bedst[1] - bedst[0] + 1):
                bedst = (start, i - 1)
            start = None
    if bedst is None:
        return None
    return timer[bedst[0]]["time"], timer[bedst[1]]["time"]


def dagnavn(d: date, i: int) -> str:
    return ["I dag", "I morgen"][i] if i < 2 else UGEDAGE[d.weekday()].capitalize()


def dato_tekst(d: date) -> str:
    return f"{UGEDAGE[d.weekday()]} {d.day}. {MAANEDER[d.month - 1]}"


def liste(navne: list[str]) -> str:
    if len(navne) <= 1:
        return "".join(navne)
    return ", ".join(navne[:-1]) + " og " + navne[-1]


def kl(h: int) -> str:
    return f"{h:02d}"


def hhmm(minutter: int) -> str:
    return f"{minutter // 60:02d}:{minutter % 60:02d}"


def varighed(minutter: int) -> str:
    t, m = divmod(int(minutter), 60)
    if not t:
        return f"{m} min"
    return f"{t} t {m:02d} min" if m else f"{t} t"


def mm(x: float) -> str:
    return f"{x:.1f}".replace(".", ",") + " mm"


def grader(x: float) -> str:
    return f"{x:.0f}".replace("-", "−") + " °C"


def aktive_ydelser(cfg: dict, d: date) -> list[str]:
    md = f"{d.month:02d}-{d.day:02d}"
    for s in cfg["saesoner"]:
        if s["fra"] <= md <= s["til"]:  # måned-dag, fx "11-20"
            return list(s["ydelser"])
    return ["algebehandling"]


def risiko(t: dict, mindst: float) -> float:
    """Andel af kilderne, der venter mindst `mindst` mm i timen."""
    rk = t.get("regn_kilder") or []
    return sum(1 for r in rk if r >= mindst) / len(rk) if rk else 0.0


# ---------------------------------------------------------------- sol og tag
def sol_op_ned(d: date, lat: float, lon: float) -> tuple[float, float]:
    """Solopgang og solnedgang som decimaltimer i dansk tid (NOAA's forenklede formel)."""
    g = 2 * math.pi / 365 * (d.timetuple().tm_yday - 1)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    dekl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    x = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(dekl)) - math.tan(la) * math.tan(dekl)
    ha = math.degrees(math.acos(max(-1.0, min(1.0, x))))
    off = datetime.combine(d, time(12), TZ).utcoffset().total_seconds() / 60
    op = 720 - 4 * (lon + ha) - eqt + off
    ned = 720 - 4 * (lon - ha) - eqt + off
    return op / 60, ned / 60


def udstraaler(h: int, sol: tuple[float, float]) -> bool:
    """Køler taget af mod himlen? Når solen er nede, den første time efter solopgang og den sidste før solnedgang."""
    return h < sol[0] + 1 or h > sol[1] - 1


def tagtemp(temp, sky, vind, udstraaling: bool, nf: dict, regn=0.0):
    """Anslået temperatur på en tagflade (nordside). Om natten er et tag koldere end luften, mest ved
    klar himmel og svag vind. Om dagen følger nordsiden luften."""
    if temp is None:
        return None
    if not udstraaling or (regn or 0) >= 0.1:  # regn = overskyet, ingen udstråling
        return temp
    lo, hi = nf.get("vind_blanding", [2.0, 6.0])
    v = vind or 0.0
    vf = 1.0 if v <= lo else 0.3 if v >= hi else 1.0 - 0.7 * (v - lo) / (hi - lo)
    klar = 1 - (sky if sky is not None else 50) / 100
    return round(temp - nf.get("udstraaling_klar", 4.0) * klar * vf, 1)


# ---------------------------------------------------------------- sammenlægning
def _region_kilde_time(data, kilde, punkt_ids, t_utc, udstraaling=False, nf=None):
    """En kildes værdi for regionen i én time.
    Status bruger det værste punkt (maks vind/regn/fugt, laveste temperatur til frost);
    nedbørssummer bruger gennemsnittet af punkterne."""
    vaerdier = [data[kilde].get(p, {}).get(t_utc) for p in punkt_ids]
    vaerdier = [v for v in vaerdier if v]
    if not vaerdier:
        return None
    temps = [v["temp"] for v in vaerdier if v.get("temp") is not None]
    regn = [(v.get("regn") or 0) for v in vaerdier]
    fugt = [v["fugt"] for v in vaerdier if v.get("fugt") is not None]
    spread = [v["temp"] - v["dug"] for v in vaerdier if v.get("dug") is not None and v.get("temp") is not None]
    tage = [(tagtemp(v.get("temp"), v.get("sky"), v.get("vind"), udstraaling, nf or {}, v.get("regn")), v.get("dug")) for v in vaerdier]
    tage = [(tg, dug) for tg, dug in tage if tg is not None]
    return {
        "tag": min(tg for tg, _ in tage) if tage else None,
        "rim": any(tg < 0 and dug is not None and dug >= tg for tg, dug in tage),
        "temp": round(sum(temps) / len(temps), 1) if temps else None,
        "tmin": min(temps) if temps else None,
        "vind": max((v.get("vind") or 0) for v in vaerdier),
        "stoed": max((v.get("stoed") or 0) for v in vaerdier),
        "regn": max(regn),
        "regn_snit": sum(regn) / len(regn),
        "fugt": max(fugt) if fugt else None,
        "dugafstand": min(spread) if spread else None,
        "sky": sum(v["sky"] for v in vaerdier if v.get("sky") is not None) / max(1, sum(1 for v in vaerdier if v.get("sky") is not None))
               if any(v.get("sky") is not None for v in vaerdier) else None,
    }


def _med(xs, dec=1):
    xs = [x for x in xs if x is not None]
    return round(median(xs), dec) if xs else None


def _vejr_time(data, kilder, pids, d: date, h: int, nu: datetime, sol=None, nf=None) -> dict:
    t_utc = datetime.combine(d, time(h), TZ).astimezone(UTC)
    ud = udstraaler(h, sol) if sol else False
    pk = {}
    for k in kilder:
        v = _region_kilde_time(data, k, pids, t_utc, ud, nf)
        if v:
            pk[k] = v
    t = {"time": h, "n": len(pk), "forbi": d == nu.date() and h < nu.hour, "kilder": pk}
    if not pk:
        return t
    vs = pk.values()
    t.update({
        "temp": _med(v["temp"] for v in vs), "tmin": _med(v["tmin"] for v in vs),
        "vind": _med(v["vind"] for v in vs), "stoed": _med(v["stoed"] for v in vs),
        "regn": round(median(v["regn"] for v in vs), 1), "regn_kilder": [v["regn"] for v in vs],
        "fugt": _med((v["fugt"] for v in vs), 0), "dugafstand": _med(v["dugafstand"] for v in vs),
        "sky": _med((v["sky"] for v in vs), 0),
        "tag": _med(v["tag"] for v in vs), "rim": sum(1 for v in vs if v["rim"]) * 2 >= len(vs),
    })
    return t


def nattefrost(alle: list[dict], cfg: dict, sol: tuple[float, float] | None = None) -> dict:
    """Frost i nat – i luften (laveste temperatur kl. 00-08) og på taget (anslået tagtemperatur
    til lidt efter solopgang) – og hvornår taget er tøet igen."""
    nf = cfg["nattefrost"]
    tom = {"niveau": None, "luft_niveau": None, "nat_min": None, "tag_min": None, "rim": False,
           "kun_tag": False, "toe_kl": None}
    nat = [t for t in alle if t["n"] and t["time"] < 8 and t.get("tmin") is not None]
    if not nat:
        return tom
    laveste = min(nat, key=lambda t: t["tmin"])
    nat_min = laveste["tmin"]
    luft = "haard" if nat_min <= nf["haard"] else ("let" if nat_min < nf["let"] else None)
    morgen_til = int(sol[0]) + 2 if sol else 8
    morgen = [t for t in alle if t["n"] and t["time"] <= morgen_til and t.get("tag") is not None]
    tag_min = min((t["tag"] for t in morgen), default=None)
    tag = None if tag_min is None else "haard" if tag_min <= nf.get("tag_roed", -2.0) else "let" if tag_min < 0 else None
    niveau = "haard" if "haard" in (luft, tag) else "let" if "let" in (luft, tag) else None
    ud = dict(tom, niveau=niveau, luft_niveau=luft, nat_min=nat_min, tag_min=tag_min, kun_tag=bool(niveau and not luft))
    if not niveau:
        return ud
    frosne = [t["time"] for t in morgen if t["tag"] < 0]
    ud["rim"] = any(t.get("rim") for t in morgen if t["tag"] < 0)
    sidst = max(frosne + [laveste["time"]] if luft else frosne)
    graense = nf["toe_haard"] if luft == "haard" else nf["toe_let"]
    # Tøet: luften har nået grænsen, og taget (nordsiden) har været over 0 °C i 2 timer i træk
    forrige = None
    for t in alle:
        if t["time"] <= sidst or not t["n"] or t.get("temp") is None:
            forrige = None
            continue
        tg = t.get("tag", t["temp"])
        if t["temp"] >= graense and tg > 0 and forrige is not None and forrige > 0:
            ud["toe_kl"] = t["time"]
            break
        forrige = tg
    return ud


# ---------------------------------------------------------------- status pr. ydelse
def foer_toe(t: dict, frost: dict) -> bool:
    return bool(frost.get("niveau")) and (frost.get("toe_kl") is None or t["time"] < frost["toe_kl"])


def _frost_paa_tag(t: dict, frost: dict, nf: dict, roed: list, gul: list) -> None:
    """Frost i luften, hård nattefrost (Jens' regel: rød til luften er toe_haard), frost/rim på taget
    (rød ved tag_roed eller koldere, ellers gul) og gul, mens taget tør op."""
    temp, tag = t.get("temp"), t.get("tag")
    if temp is None:
        return
    if temp < 0:
        roed.append("frost")
    elif foer_toe(t, frost) and frost.get("luft_niveau") == "haard" and temp < nf["toe_haard"]:
        roed.append("nattefrost")
    elif tag is not None and tag <= nf.get("tag_roed", -2.0):
        roed.append("tagfrost")
    elif tag is not None and tag < 0:
        gul.append("tagfrost")
    elif foer_toe(t, frost):
        gul.append("nattefrost")


def status_time(yid: str, y: dict, t: dict, frost: dict, nf: dict, efter: list[dict],
                foer: list[dict] | None = None) -> tuple[str, list[str]]:
    roed, gul = [], []
    stoed = t.get("stoed")
    if stoed is not None:
        if stoed > y["vind_roed"]:
            roed.append("vind")
        elif stoed >= y["vind_gul"]:
            gul.append("vind")
    temp = t.get("temp")

    if yid == "maling":
        if temp is not None:
            if temp < y["temp_gul"]:
                roed.append("kulde")
            elif temp < y["temp_min"]:
                gul.append("kulde")
        rk = t.get("regn_kilder") or []
        if t["regn"] >= y["regn_chance"] or risiko(t, y["regn_chance"]) >= 0.5:
            roed.append("regn")
        elif any(r >= y["regn_chance"] for r in rk):
            # lille risiko: kun ok, hvis de kilder, der venter regn, venter meget lidt
            (gul if max(rk) < y["regn_lille"] else roed).append("regn")
        _frost_paa_tag(t, frost, nf, roed, gul)
        fugt, afst = t.get("fugt"), t.get("dugafstand")
        if fugt is not None and fugt >= y["fugt_roed"]:
            roed.append("fugt")
        elif (fugt is not None and fugt >= y["fugt_gul"]) or (afst is not None and afst < y["dugpunkt_margin"]):
            gul.append("fugt")
    elif yid == "tagrender":
        # Tagrender kan næsten altid køres – også i regn og kulde – bare det ikke er frosset til.
        # Efter nattefrost skal der have været ca. 3 timer i træk over frysepunktet.
        if temp is not None and temp < 0:
            roed.append("frost")
        elif frost["niveau"] and temp is not None:
            i_traek = 0
            for f in reversed((foer or []) + [t]):
                tg = f.get("tag") if f.get("tag") is not None else f.get("temp")
                if f.get("n") and tg is not None and tg > 0:
                    i_traek += 1
                else:
                    break
            if i_traek < y.get("timer_over_frysepunkt", 3):
                roed.append("nattefrost")
        if t["regn"] >= y["regn_roed"]:
            roed.append("regn")
        elif t["regn"] >= y["regn_gul"]:
            gul.append("regn")
    else:
        _frost_paa_tag(t, frost, nf, roed, gul)
        if t["regn"] >= y["regn_roed"]:
            roed.append("regn")
        elif t["regn"] >= y["regn_gul"] or risiko(t, y["regn_chance"]) >= 0.5:
            gul.append("regn")
        if y.get("regnfri_efter") and "regn" not in roed + gul:
            naeste = efter[: y["regnfri_efter"]]
            if any(e.get("n") and e["regn"] >= y["regn_gul"] for e in naeste):
                gul.append("regn_snart")
    if roed:
        return ROED, roed + gul
    if gul:
        return GUL, gul
    return GROEN, []


def _er_vaad(t, y) -> bool:
    return t["regn"] >= y.get("regn_gul", 0.1) or risiko(t, y.get("regn_chance", 0.3)) >= 0.5


def forloeb(timer: list[dict], regn_gul=0.1, regn_chance=0.3) -> str:
    """Kort tekst om, hvordan regnen udvikler sig hen over arbejdsdagen."""
    ts = [t for t in timer if t["n"] > 0]
    if not ts:
        return ""
    y = {"regn_gul": regn_gul, "regn_chance": regn_chance}
    segs = []  # [vaad, fra_time, til_time_eksklusiv]
    for t in ts:
        v = _er_vaad(t, y)
        if segs and segs[-1][0] == v:
            segs[-1][2] = t["time"] + 1
        else:
            segs.append([v, t["time"], t["time"] + 1])
    if len(segs) == 1:
        if segs[0][0]:
            return "Regn eller byger hele dagen"
        lille = any(risiko(t, 0.1) > 0 for t in ts)
        return "Tørt hele dagen" + (" (lille risiko for dryp)" if lille else "")
    if len(segs) == 2:
        skift = segs[1][1]
        return f"Tørt til kl. {kl(skift)}, derefter regn" if not segs[0][0] else f"Regn til kl. {kl(skift)}, derefter tørt"
    if len(segs) == 3:
        a, b = segs[1][1], segs[1][2]
        return f"Regn kl. {kl(a)}–{kl(b)}, ellers tørt" if segs[1][0] else f"Tørt kl. {kl(a)}–{kl(b)}, ellers regn"
    toerre = [s for s in segs if not s[0] and s[2] - s[1] >= 2]
    if toerre:
        return "Skiftende byger – tørt kl. " + liste([f"{kl(s[1])}–{kl(s[2])}" for s in toerre])
    return "Skiftende byger hele dagen"


def impregneringsdag(dage: list[list[dict]], j: int, ic: dict, fra: int) -> dict | None:
    """Kan fliser imprægneres dag j? Kræver tørre fliser (tørt siden middag dagen før), tørt hele dagen og
    natten efter, mindst temp_min °C. "god" = også lunt og mest sol. None = for lidt data til at vurdere."""
    if j >= len(dage):
        return None
    dag = dage[j]
    midt = [t for t in dag if 10 <= t["time"] <= 16 and t["n"]]
    if len(midt) < 5:
        return None

    def toer(ts):
        return all(t["regn"] < 0.1 and risiko(t, 0.3) < 0.5 for t in ts if t["n"])

    foer = [t for t in dag if t["time"] < fra]
    if j > 0:
        foer += [t for t in dage[j - 1] if t["time"] >= ic["toert_foer_fra"]]
    efter = [t for t in dag if t["time"] >= fra]
    if j + 1 < len(dage):
        efter += [t for t in dage[j + 1] if t["time"] < ic["toert_efter_til"]]
    tmin = min(t["temp"] for t in midt)
    tmax = max(t["temp"] for t in midt)
    skyer = [t["sky"] for t in midt if t.get("sky") is not None]
    sky = round(sum(skyer) / len(skyer)) if skyer else None
    if not (toer(foer) and toer(efter)) or tmin < ic["temp_min"]:
        return {"niveau": None, "tmax": tmax, "sky": sky}
    god = tmax >= ic["temp_god"] and (sky is None or sky <= ic["sky_god"])
    return {"niveau": "god" if god else "mulig", "tmax": tmax, "sky": sky}


def frost_tekst(frost: dict) -> str:
    if not frost.get("niveau"):
        return ""
    toe = f", tøet ca. kl. {kl(frost['toe_kl'])}" if frost.get("toe_kl") is not None else ", tør ikke rigtigt op"
    if frost.get("kun_tag"):
        art = "Rim på tagene" if frost.get("rim") else "Frost på tagene"
        return f"{art} (tag ca. {grader(frost['tag_min'])} ved {grader(frost['nat_min'])} i luften){toe}"
    art = "Hård nattefrost" if frost["niveau"] == "haard" else "Let nattefrost"
    tag = (f", tag ca. {grader(frost['tag_min'])}" if frost.get("tag_min") is not None
           and frost["tag_min"] < frost["nat_min"] - 0.5 else "")
    return f"{art} ({grader(frost['nat_min'])}{tag}){toe}"


# ---------------------------------------------------------------- oversigt, kørsel, score
def _oversigt(yid: str, y: dict, timer: list[dict], alle: list[dict], kilder: list[str]) -> dict:
    gyldige = [t for t in timer if t["n"] > 0]
    if not gyldige:
        return {"status": None, "n": 0}
    c = Counter(t["status"] for t in gyldige)
    groenne, gule, roede = c[GROEN], c[GUL], c[ROED]
    per_kilde = {}
    for k in kilder:
        vs = [t["kilder"][k] for t in gyldige if k in t["kilder"]]
        if len(vs) >= 0.8 * len(gyldige):
            per_kilde[k] = {
                "regn_sum": round(sum(v["regn_snit"] for v in vs), 1),
                "stoed_max": round(max(v["stoed"] for v in vs), 1),
                "tmax": round(max(v["temp"] for v in vs if v["temp"] is not None), 1),
            }
    temps = [t["temp"] for t in gyldige if t["temp"] is not None]
    summer = [v["regn_sum"] for v in per_kilde.values()]
    regn_sum = round(median(summer), 1) if summer else round(sum(t["regn"] for t in gyldige), 1)
    aarsager = Counter(a for t in gyldige if t["status"] == ROED for a in t["aarsager"])
    ov = {
        "status": None, "groenne": groenne, "gule": gule, "roede": roede, "n": len(gyldige),
        "vindue": laengste(timer, lambda t: t["status"] == GROEN),
        "vindue_ikke_roed": laengste(timer, lambda t: t["status"] in (GROEN, GUL)),
        "tmin": min(temps) if temps else None, "tmax": max(temps) if temps else 0,
        "stoed_max": max(t["stoed"] for t in gyldige), "regn_sum": regn_sum,
        "vind_max": max((t["vind"] or 0) for t in gyldige),
        "regnrisiko_max": max(t["regnrisiko"] for t in gyldige),
        "regnchance": round(100 * sum(1 for s in summer if s >= 0.5) / len(summer)) if summer else None,
        "hovedaarsag": aarsager.most_common(1)[0][0] if aarsager else None,
        "enighed": enighed(per_kilde), "per_kilde": per_kilde,
        "kilder_n": max(t["n"] for t in gyldige),
    }
    if yid == "maling":
        v = ov["vindue_ikke_roed"]
        ok = bool(v) and v[1] - v[0] + 1 >= y["min_timer"]
        if ok:  # skal holde tørt fra start til toert_til
            senere = [t for t in alle if t["n"] and v[0] <= t["time"] < y["toert_til"]]
            ok = all(t["regn"] < y["regn_chance"] and risiko(t, y["regn_chance"]) < 0.5 for t in senere)
        ov["maledag"] = ok
        if ok:
            gr = sum(1 for t in timer if t["n"] and v[0] <= t["time"] <= v[1] and t["status"] == GROEN)
            ov["status"] = GROEN if gr >= y["min_timer"] else GUL
        else:
            ov["status"] = ROED
            if v and not aarsager:
                ov["hovedaarsag"] = Counter(a for t in gyldige for a in t["aarsager"]).most_common(1)[0][0] \
                    if any(t["aarsager"] for t in gyldige) else "regn"
    else:
        # Kun timer med data tæller – en dag må ikke blive rød, fordi prognosen ikke rækker så langt
        n = len(gyldige)
        if n < 4:
            ov["status"] = None
        elif groenne >= 0.6 * n:
            ov["status"] = GROEN
        elif groenne + gule >= 0.45 * n:
            ov["status"] = GUL
        else:
            ov["status"] = ROED
    ov["delvis"] = len(gyldige) < len(timer)
    return ov


def enighed(per_kilde: dict) -> str:
    if len(per_kilde) < 2:
        return "ukendt"
    regn = [v["regn_sum"] for v in per_kilde.values()]
    stoed = [v["stoed_max"] for v in per_kilde.values()]
    r_spred, s_spred = max(regn) - min(regn), max(stoed) - min(stoed)
    if (min(regn) < 0.5 and max(regn) >= 2) or r_spred >= 4 or s_spred >= 6:
        return "lav"
    if r_spred >= 1.5 or s_spred >= 3:
        return "middel"
    return "hoej"


def koersel(yid: str, y: dict, ov: dict, timer: list[dict], d: date, cfg: dict, koretider: dict | None,
            pids: list[str], nu: datetime) -> dict | None:
    """Hvornår skal holdet køre fra basen for at nå det bedste vindue i regionen?"""
    if not koretider:
        return None
    minutter = [koretider["minutter"][p] for p in pids if p in koretider.get("minutter", {})]
    if not minutter:
        return None
    korer = round(sum(minutter) / len(minutter) * (1 + cfg.get("koretid_tillaeg", 0) / 100))
    th, tm = (int(x) for x in cfg.get("tidligste_afgang", "06:00").split(":"))
    tidligst = th * 60 + tm
    if d == nu.date():
        nu_min = nu.hour * 60 + nu.minute
        tidligst = max(tidligst, -(-nu_min // 15) * 15)  # rundet op til nærmeste kvarter
    ankomst_tidligst = tidligst + korer
    # En time tæller, hvis holdet er fremme senest en halv time inde i den
    brugbare = [t for t in timer if t["n"] > 0 and t["time"] * 60 + 30 >= ankomst_tidligst]
    ud = {"korer_min": korer, "korer": varighed(korer), "min_min": min(minutter), "max_min": max(minutter),
          "groenne": sum(1 for t in brugbare if t["status"] == GROEN),
          "gule": sum(1 for t in brugbare if t["status"] == GUL)}
    if yid == "maling":
        vindue = laengste(brugbare, lambda t: t["status"] != ROED) if ov.get("maledag") else None
        typ = GROEN
    else:
        # 1) grønt vindue, 2) tørt vindue, 3) ikke-rødt vindue med byger
        vindue, typ = laengste(brugbare, lambda t: t["status"] == GROEN), GROEN
        if not vindue or vindue[1] - vindue[0] < 1:
            v2 = laengste(brugbare, lambda t: t["status"] != ROED and not _er_vaad(t, y))
            vindue, typ = (v2, "toert") if v2 else (vindue, typ)
        if not vindue:
            v3 = laengste(brugbare, lambda t: t["status"] in (GROEN, GUL))
            if v3:
                vindue, typ = v3, GUL
    if not vindue:
        ud["ingen"] = True
        return ud
    start = max(vindue[0] * 60, ankomst_tidligst)
    afgang = (start - korer) // 5 * 5
    ud.update({"afgang": hhmm(afgang), "ankomst": hhmm(-(-(afgang + korer) // 5) * 5), "til": kl(vindue[1] + 1),
               "type": typ, "timer": round(vindue[1] + 1 - start / 60, 1)})
    return ud


def _score(yid: str, ov: dict) -> float:
    """Hvor god er dagen for ydelsen – inkl. køretid fra basen, hvis den kendes."""
    if not ov.get("status"):
        return -999
    k = ov.get("koersel")
    groenne, gule = (k["groenne"], k["gule"]) if k else (ov["groenne"], ov["gule"])
    if yid == "maling":
        timer = (k or {}).get("timer", 0) if k else (ov["groenne"] + ov["gule"])
        return round((20 + timer + groenne * 0.5) if ov.get("maledag") else groenne * 0.5 - 5, 1)
    if yid == "fliserens":
        imp = (ov.get("impregnering") or {}).get("niveau")
        bonus = {"god": 10, "mulig": 4}.get(imp, 0)
        return round(groenne * 1.5 + gule * 0.5 + bonus - ov["regn_sum"] * 0.1, 1) if ov["status"] != ROED else round(groenne * 0.2, 1)
    regnvaegt = 0.2 if yid == "tagrender" else 0.7
    score = groenne * 2 + gule * 0.5 - ov["regn_sum"] * regnvaegt - max(0, ov["stoed_max"] - 12) * 0.3 \
        + min(ov["tmax"], 10) * 0.05
    return round(score, 1)


def _maledage(cfg, alle_dage, lang, kilder, fra, til, nf) -> list[dict]:
    """Er der maledag i regionen de næste 7 dage? Bruges til bemærkningen om malervejr."""
    ym = cfg["ydelser"].get("maling")
    if not ym:
        return []
    ud = []
    for j, dj in enumerate(lang):
        aj = alle_dage[j]
        fj = nattefrost(aj, cfg)
        tj = []
        for t in aj:
            if not fra <= t["time"] <= til:
                continue
            if not t["n"]:
                tj.append(dict(t, status=None, aarsager=[], regnrisiko=0))
                continue
            st, aa = status_time("maling", ym, t, fj, nf, [e for e in aj if e["time"] > t["time"]])
            tj.append(dict(t, status=st, aarsager=aa, regnrisiko=0))
        o = _oversigt("maling", ym, tj, aj, kilder)
        ud.append({"dato": dj.isoformat(), "maledag": bool(o.get("maledag")), "tmax": o.get("tmax"),
                   "kilder_n": o.get("kilder_n", 0)})
    return ud


def malervejr(res: dict, fd: int) -> str | None:
    """Bemærkning, når der er mindst 2 maledage i træk inden for prognosen."""
    if not res["regioner"] or not res["regioner"][0].get("maledage"):
        return None
    antal = len(res["regioner"][0]["maledage"])
    pr_dag = [[r for r in res["regioner"] if r["maledage"][j]["maledag"]] for j in range(antal)]
    j = fd
    while j < antal:
        if not pr_dag[j]:
            j += 1
            continue
        start = j
        while j < antal and pr_dag[j]:
            j += 1
        if j - start >= 2:
            dage = range(start, j)
            taeller = Counter(r["id"] for k in dage for r in pr_dag[k])
            navne = {r["id"]: r["navn"] for k in dage for r in pr_dag[k]}
            bedst = [navne[i] for i, n in taeller.most_common() if n >= 2] or [navne[i] for i, _ in taeller.most_common()]
            tmax = max(r["maledage"][k]["tmax"] for k in dage for r in pr_dag[k])
            idag = date.fromisoformat(res["dage"][0]["dato"])
            fra_d, til_d = idag + timedelta(days=start), idag + timedelta(days=j - 1)
            periode = f"{dagnavn(fra_d, start).lower()}–{dagnavn(til_d, j - 1).lower()}"
            usikker = " Prognosen er usikker så langt frem." if j - 1 >= 3 else ""
            return (f"Malervejr på vej: {periode} ser ud til at give gode maledage i {liste(bedst[:4])} "
                    f"(tørt og op til {grader(tmax)}). Overvej at lægge maleopgaver der.{usikker}")
    return None


def _fliserens(ov: dict, imp: list, di: int, ic: dict, lang: list[date]) -> None:
    """Rens kan laves i regnvejr, men der skal komme en tør dag til imprægnering 1-3 dage efter."""
    rens_ok = ov["status"] != ROED
    kandidater = [(j, imp[j]) for j in range(di + ic["dage_efter_min"], di + ic["dage_efter_max"] + 1)]
    ukendt = any(x is None for _, x in kandidater)
    god = next(((j, x) for j, x in kandidater if x and x["niveau"] == "god"), None)
    mulig = next(((j, x) for j, x in kandidater if x and x["niveau"] == "mulig"), None)
    valgt = god or mulig
    if valgt:
        j, x = valgt
        ov["impregnering"] = {"dato": lang[j].isoformat(), "dag": dagnavn(lang[j], j).lower(),
                              "dage_efter": j - di, "niveau": x["niveau"], "tmax": x["tmax"], "sky": x["sky"]}
    else:
        ov["impregnering"] = {"niveau": None, "ukendt": ukendt}
    if not rens_ok:
        ov["status"] = ROED
    elif god:
        ov["status"] = GROEN
    elif mulig or ukendt:
        ov["status"] = GUL
    else:
        ov["status"], ov["hovedaarsag"] = ROED, "ingen_imp"


# ---------------------------------------------------------------- hovedfunktion
def analyser(cfg: dict, data: dict, fejl: dict, nu: datetime, forrige: dict | None = None,
             koretider: dict | None = None) -> dict:
    nu = nu.astimezone(TZ)
    fra, til = cfg["arbejdsdag"]["fra"], cfg["arbejdsdag"]["til"]
    nf = cfg["nattefrost"]
    kilder = sorted(data)
    idag = nu.date()
    datoer = [idag + timedelta(days=i) for i in range(3)]
    lang = [idag + timedelta(days=i) for i in range(7)]  # fliserens kigger efter imprægneringsdage
    ic = cfg["ydelser"].get("fliserens", {}).get("impraegnering")

    regioner = []
    for reg in cfg["regioner"]:
        pids = [f"{reg['id']}/{i}" for i in range(len(reg["punkter"]))]
        r_ud = {"id": reg["id"], "navn": reg["navn"], "kort": reg.get("kort", reg["navn"]),
                "punkter": [p["navn"] for p in reg["punkter"]], "dage": [],
                "prioritet": reg.get("prioritet", "normal")}
        fradrag = cfg.get("lav_prioritet_fradrag", 8) if reg.get("prioritet") == "lav" else 0
        lat = sum(p["lat"] for p in reg["punkter"]) / len(reg["punkter"])
        lon = sum(p["lon"] for p in reg["punkter"]) / len(reg["punkter"])
        sole = [sol_op_ned(d, lat, lon) for d in lang]
        alle_dage = [[_vejr_time(data, kilder, pids, d, h, nu, sole[i], nf) for h in range(24)]
                     for i, d in enumerate(lang)]
        imp = [impregneringsdag(alle_dage, j, ic, fra) if ic else None for j in range(len(lang))]
        r_ud["maledage"] = _maledage(cfg, alle_dage, lang, kilder, fra, til, nf)
        for di, d in enumerate(datoer):
            alle = alle_dage[di]
            arbejde = [t for t in alle if fra <= t["time"] <= til]
            frost = nattefrost(alle, cfg, sole[di])
            frost["sol_op"] = sole[di][0]
            for t in alle:  # til visningen: isblå stribe på frosne tage og streg, hvor taget er tøet
                t["tagfrost"] = bool(t.get("n")) and ((t.get("tag") is not None and t["tag"] < 0) or foer_toe(t, frost))
                t["toe"] = frost["toe_kl"] is not None and t["time"] == frost["toe_kl"]
            doegn = {k: [t["kilder"][k]["regn_snit"] for t in alle if k in t.get("kilder", {})] for k in kilder}
            doegn_sum = [sum(v) for v in doegn.values() if len(v) >= 20]
            aktive = aktive_ydelser(cfg, d)
            ydelser = {}
            for yid in cfg["ydelser"]:  # alle ydelser beregnes; kun dem i sæson kommer med i planen
                y = cfg["ydelser"][yid]
                timer = []
                for t in arbejde:
                    if not t["n"]:
                        timer.append(dict(t, status=None, aarsager=[], regnrisiko=0))
                        continue
                    efter = [e for e in alle if e["time"] > t["time"]]
                    foer = [e for e in alle if e["time"] < t["time"]]
                    st, aarsager = status_time(yid, y, t, frost, nf, efter, foer)
                    timer.append(dict(t, status=st, aarsager=aarsager,
                                      regnrisiko=round(100 * risiko(t, y.get("regn_chance", 0.3)))))
                ov = _oversigt(yid, y, timer, alle, kilder)
                if yid == "fliserens" and ov.get("status") and ic:
                    _fliserens(ov, imp, di, ic, lang)
                if ov.get("status"):
                    ov["regn_doegn"] = round(median(doegn_sum), 1) if doegn_sum else None
                    ov["forloeb"] = forloeb(arbejde)
                    ov["frost"] = frost
                    ov["koersel"] = koersel(yid, y, ov, timer, d, cfg, koretider, pids, nu)
                ov["score"] = _score(yid, ov)
                ov["vejrscore"] = _score(yid, dict(ov, koersel=None))  # kun vejret, uden køretid
                if fradrag and ov.get("status"):  # få kunder her – anbefales kun, hvis det er markant bedre
                    ov["score"] -= fradrag
                    ov["vejrscore"] -= fradrag
                ydelser[yid] = {"timer": timer, "oversigt": ov, "i_saeson": yid in aktive}
            primaer = ydelser[aktive[0]]
            r_ud["dage"].append({
                "dato": d.isoformat(), "ydelser": aktive, "y": ydelser, "frost": frost, "vejr": arbejde,
                "timer": primaer["timer"], "oversigt": primaer["oversigt"],
            })
        regioner.append(r_ud)

    dage = [{"dato": d.isoformat(), "label": dagnavn(d, i), "tekst": dato_tekst(d),
             "ydelser": aktive_ydelser(cfg, d)} for i, d in enumerate(datoer)]
    fokus = 1 if nu.hour >= 14 else 0
    res = {
        "genereret": nu.isoformat(timespec="minutes"),
        "kilder_ok": kilder,
        "kilder_fejl": fejl,
        "dage": dage,
        "fokusdag": fokus,
        "base": cfg.get("base", {}).get("navn") if koretider else None,
        "ydelse_navne": {k: v["navn"] for k, v in cfg["ydelser"].items()},
        "regioner": regioner,
    }
    res["anbefalinger"] = anbefalinger(res, cfg, forrige)
    return res


# ---------------------------------------------------------------- anbefalinger
def _rute(ov: dict, base: str | None) -> str:
    k = ov.get("koersel")
    if not k or not base:
        return ""
    if k.get("ingen"):
        return f" Ingen brugbare timer efter {k['korer']} kørsel fra {base}."
    godt = {GROEN: "godt vejr", "toert": "tørt", GUL: "brugbart (byger)"}[k["type"]]
    return f" Kør fra {base} kl. {k['afgang']} (ca. {k['korer']}), fremme {k['ankomst']}, {godt} til kl. {k['til']}."


def _temp_tekst(o):
    if o.get("tmin") is None:
        return ""
    if round(o["tmin"]) == round(o["tmax"]):
        return f"ca. {grader(o['tmax'])}"
    return f"{grader(o['tmin'])[:-3]} til {grader(o['tmax'])}"


def anbefalinger(res: dict, cfg: dict, forrige: dict | None, fd: int | None = None) -> list[dict]:
    fd = res["fokusdag"] if fd is None else fd
    base = res.get("base")
    dag = res["dage"][fd]
    dagtekst = dag["label"].lower()
    aktive = dag["ydelser"]
    primaer = aktive[0]
    fund = []

    def tilfoej(prioritet, typ, tekst):
        fund.append({"prioritet": prioritet, "type": typ, "tekst": tekst})

    def regs(yid):
        return [(r, r["dage"][fd]) for r in res["regioner"] if r["dage"][fd]["y"][yid]["oversigt"].get("status")]

    def ov(d, yid):
        return d["y"][yid]["oversigt"]

    if not regs(primaer):
        return [{"type": "advarsel", "prioritet": 100, "tekst": "Ingen prognosedata lige nu – tjek dmi.dk."}]

    # 1) Dagens plan – én linje pr. aktiv ydelse, altid med et konkret forslag
    for i, yid in enumerate(aktive):
        y = cfg["ydelser"][yid]
        navn = y["navn"]
        rs = sorted(regs(yid), key=lambda x: ov(x[1], yid)["score"], reverse=True)
        if not rs:
            continue
        prio = 100 if i == 0 else 70 - i
        top_r, top_d = rs[0]
        o = ov(top_d, yid)
        if yid == "maling" and i > 0:
            continue  # maling nævnes kun som bemærkning om malervejr (se længere nede)
        if yid == "maling":
            maledage = [r for r, d in rs if ov(d, yid).get("maledag")]
            if maledage:
                tilfoej(prio + 1, "god", f"Maledag {dagtekst} i {liste([r['navn'] for r in maledage[:4]])} – prioritér maling. "
                        f"Bedst: {top_r['navn']}, op til {grader(o['tmax'])}, {o['forloeb'].lower()}.{_rute(o, base)}")
            else:
                tmax = max(ov(d, yid)["tmax"] for _, d in rs)
                grund = (f"højst {grader(tmax)}, kræver {grader(y['temp_min'])}" if tmax < y["temp_min"]
                         else "regn eller for høj luftfugtighed")
                andet = next((cfg["ydelser"][a]["navn"].lower() for a in aktive if a != "maling"), None)
                tilfoej(prio + 1, "info", f"Ingen maledag {dagtekst} ({grund})." + (f" Brug dagen på {andet}." if andet else ""))
            continue
        if yid == "fliserens":
            gode = [(r, d) for r, d in rs if ov(d, yid)["status"] == GROEN]
            gule = [(r, d) for r, d in rs if ov(d, yid)["status"] == GUL]
            if gode:
                im = ov(gode[0][1], yid)["impregnering"]
                sol = ", mest sol" if im.get("sky") is not None and im["sky"] <= cfg["ydelser"][yid]["impraegnering"]["sky_god"] else ""
                tilfoej(prio, "god", f"Fliserensning: rens {dagtekst} i {liste([r['navn'] for r, _ in gode[:3]])} – "
                        f"tør dag til imprægnering {im['dag']} (op til {grader(im['tmax'])}{sol}).")
            elif gule:
                im = ov(gule[0][1], yid)["impregnering"]
                hvornaar = (f"{im['dag']} ser ud til at kunne bruges, men ikke optimalt" if im.get("niveau")
                            else "dagene efter ligger uden for prognosen endnu")
                tilfoej(prio, "info", f"Fliserensning: rens kan laves {dagtekst} i {liste([r['navn'] for r, _ in gule[:3]])}, "
                        f"men imprægneringen er usikker – {hvornaar}.")
            else:
                tilfoej(prio, "info", f"Fliserensning: vent – ingen tørre dage til imprægnering 1-3 dage efter {dagtekst}.")
            continue
        mulige = [(r, d) for r, d in rs if ov(d, yid)["status"] != ROED]
        naeste = [r["navn"] for r, d in rs[1:2] if ov(d, yid)["status"] != ROED and ov(d, yid)["score"] >= o["score"] - 1.5]
        frost = frost_tekst(o.get("frost") or {})
        detaljer = f"{o['forloeb'].lower()}" + (f", {frost[0].lower() + frost[1:]}" if frost else "") + \
            f", {_temp_tekst(o)}, vind op til {o['vind_max']:.0f} m/s (stød {o['stoed_max']:.0f}), {mm(o['regn_sum'])} i arbejdstiden."
        if yid == "tagrender" and i > 0:
            # Tagrender kan næsten altid køres – nævn kun, hvor/hvornår det først er tøet
            senere, aldrig = [], []
            for r, d in rs:
                ts = [t for t in d["y"][yid]["timer"] if t["n"] and not t["forbi"]]
                if not ts or all(t["status"] != ROED for t in ts):
                    continue
                fri = next((t["time"] for t in ts if t["status"] != ROED), None)
                (senere.append((r["navn"], fri)) if fri is not None else aldrig.append(r["navn"]))
            tekst = f"{navn}: kan køres overalt {dagtekst}"
            if senere:
                tekst += ", men først " + liste([f"fra ca. kl. {kl(h)} i {n}" for n, h in senere[:4]]) + " (skal være tøet)"
            if aldrig:
                tekst += f"; ikke i {liste(aldrig)} (frost eller hård blæst hele dagen)"
            if len(aldrig) == len(rs):
                tekst = f"{navn}: frosset til eller for blæsende overalt {dagtekst}"
            tilfoej(prio, "info", tekst + ".")
            continue
        if mulige and i > 0:
            # Ydelse nr. 2: kort – hvor kan det også lade sig gøre?
            def vindue(od):
                k = od.get("koersel") or {}
                if k.get("afgang"):  # fra ankomst – tager højde for køretid og passerede timer
                    return f" kl. {k['ankomst']}–{k['til']}"
                v = od.get("vindue") or od.get("vindue_ikke_roed")
                return f" kl. {kl(v[0])}–{kl(v[1] + 1)}" if v else ""
            steder = [f"{r['navn']}{vindue(ov(d, yid))}" for r, d in mulige[:3]]
            tilfoej(prio, "info", f"{navn}: også muligt i {liste(steder)}.")
        elif mulige:
            tilfoej(prio, "god" if o["status"] == GROEN else "info",
                    f"{navn}: bedst i {liste([top_r['navn']] + naeste)} – {detaljer}{_rute(o, base)}")
        elif i > 0:
            grund = Counter(ov(d, yid)["hovedaarsag"] for _, d in rs).most_common(1)[0][0]
            tilfoej(prio, "info", f"{navn}: ikke muligt {dagtekst} (mest {AARSAG.get(grund, 'vejret')}).")
        else:
            grund = Counter(ov(d, yid)["hovedaarsag"] for _, d in rs).most_common(1)[0][0]
            tilfoej(prio, "advarsel", f"{navn}: svært {dagtekst} overalt (mest {AARSAG.get(grund, 'vejret')}). "
                    f"Bedste mulighed: {top_r['navn']} – {detaljer}{_rute(o, base)}")

    p_regs = regs(primaer)

    # Bemærkning om malervejr de kommende dage (2+ maledage i træk)
    mv = malervejr(res, fd)
    if mv:
        tilfoej(84, "god", mv)

    # 2) Nattefrost – tagene skal tø, før vi går i gang
    for niveau, prio in (("haard", 95), ("let", 87)):
        alle_grp = [(r, d["frost"]) for r, d in p_regs if d["frost"]["niveau"] == niveau]
        # Frost i luften og frost/rim kun på tagene (plusgrader i luften, klar himmel) nævnes hver for sig
        for kun_tag in (False, True):
            grp = [(r, f) for r, f in alle_grp if bool(f.get("kun_tag")) == kun_tag]
            if not grp:
                continue
            toe = [f["toe_kl"] for _, f in grp]
            hvornaar = (f"det er tøet ca. kl. {kl(max(toe))}" if all(h is not None for h in toe)
                        else "det tør måske ikke op i løbet af dagen")
            tag_min = min((f["tag_min"] for _, f in grp if f.get("tag_min") is not None), default=None)
            if kun_tag:
                art = "Rim på tagene" if any(f.get("rim") for _, f in grp) else "Frost på tagene"
                hvor = (f"tag ca. {grader(tag_min)}, selvom luften er {grader(min(f['nat_min'] for _, f in grp))} "
                        f"– klar himmel og svag vind")
            else:
                art = "Hård nattefrost" if niveau == "haard" else "Let nattefrost"
                hvor = f"ned til {grader(min(f['nat_min'] for _, f in grp))}" + (
                    f", tag ca. {grader(tag_min)}" if tag_min is not None else "")
            tilfoej(prio, "advarsel", f"{art} i {liste([r['navn'] for r, _ in grp])} ({hvor}) – "
                    f"start først, når tagene er tøet; {hvornaar}.")

    # 3) Mindst regn i løbet af arbejdsdagen
    kerne = [x for x in p_regs if x[0].get("prioritet") != "lav"] or p_regs
    toerst = sorted(kerne, key=lambda x: (ov(x[1], primaer)["regn_sum"], -ov(x[1], primaer)["score"]))
    if all(ov(d, primaer)["regn_sum"] < 0.2 for _, d in p_regs):
        tilfoej(92, "god", f"Tørvejr i hele landet {dagtekst} i arbejdstiden.")
    else:
        tre = [f"{r['navn']} {mm(ov(d, primaer)['regn_sum'])}" for r, d in toerst[:3]]
        v = toerst[-1]
        tilfoej(92, "info", f"Mindst regn kl. {kl(cfg['arbejdsdag']['fra'])}–{kl(cfg['arbejdsdag']['til'] + 1)}: "
                f"{liste(tre)}. Mest: {v[0]['navn']} {mm(ov(v[1], primaer)['regn_sum'])}.")

    # 4) Tæt på basen
    if base:
        lokal = min(p_regs, key=lambda x: (ov(x[1], primaer).get("koersel") or {}).get("korer_min", 9999))
        top_id = max(p_regs, key=lambda x: ov(x[1], primaer)["score"])[0]["id"]
        if lokal[0]["id"] != top_id:
            lo = ov(lokal[1], primaer)
            tilfoej(91, "info", f"Tæt på {base} ({lokal[0]['navn']}, {cfg['ydelser'][primaer]['navn'].lower()}): "
                    f"{lo['forloeb'].lower()}, {mm(lo['regn_sum'])} i arbejdstiden.{_rute(lo, base)}")

    # 5) Undgå (primær ydelse)
    roede = [(r, d) for r, d in p_regs if ov(d, primaer)["status"] == ROED]
    if roede and len(roede) < len(p_regs) and primaer != "maling":
        pr_aarsag = {}
        for r, d in roede:
            pr_aarsag.setdefault(ov(d, primaer)["hovedaarsag"], []).append((r, d))
        for aarsag, lst in pr_aarsag.items():
            ekstra = ""
            if aarsag == "vind":
                ekstra = f" (stød op til {max(ov(d, primaer)['stoed_max'] for _, d in lst):.0f} m/s)"
            elif aarsag == "regn":
                ekstra = f" (op til {mm(max(ov(d, primaer)['regn_sum'] for _, d in lst))} i arbejdstiden)"
            tilfoej(89, "advarsel", f"Undgå {liste([r['navn'] for r, _ in lst])} – {AARSAG.get(aarsag, 'vejret')}{ekstra}.")

    # 6) Regn der kommer ind / opklaring
    ankomst, opklaring = {}, {}
    for r, d in p_regs:
        timer = [t for t in d["vejr"] if t["n"] > 0]
        vaad = [t["regn"] >= 0.1 and risiko(t, 0.3) >= 0.5 for t in timer]
        if len(vaad) < 4:
            continue
        if not any(vaad[:2]):
            for i in range(2, len(vaad) - 1):
                if vaad[i] and vaad[i + 1]:
                    ankomst.setdefault(timer[i]["time"], []).append(r["navn"])
                    break
        elif vaad[0]:
            for i in range(1, len(vaad) - 2):
                if not any(vaad[i:]):
                    opklaring.setdefault(timer[i]["time"], []).append(r["navn"])
                    break
    for h, navne_r in sorted(ankomst.items())[:2]:
        tilfoej(85, "advarsel", f"Regn når {liste(navne_r)} ca. kl. {kl(h)} – algebehandling skal være færdig "
                f"senest en time før.")
    for h, navne_r in sorted(opklaring.items())[:2]:
        tilfoej(74, "info", f"{liste(navne_r)} tørrer op fra ca. kl. {kl(h)}.")

    # 7) Ændring siden sidste kørsel / i morges
    if forrige:
        gamle = {}
        for r in forrige.get("regioner", []):
            for d in r.get("dage", []):
                if d.get("dato") == dag["dato"] and d.get("oversigt", {}).get("status"):
                    gamle[r["id"]] = d["oversigt"]
        bedre, vaerre = [], []
        for r, d in p_regs:
            if r["id"] in gamle:
                diff = ov(d, primaer)["groenne"] - gamle[r["id"]]["groenne"]
                if diff >= 3:
                    bedre.append((r["navn"], diff))
                elif diff <= -3:
                    vaerre.append((r["navn"], -diff))
        kl_f = forrige.get("genereret", "")[11:16]
        if vaerre:
            tilfoej(88, "advarsel", f"Forværret siden kl. {kl_f}: {liste([n for n, _ in vaerre])} har mistet {max(x for _, x in vaerre)} gode timer.")
        if bedre:
            tilfoej(76, "god", f"Bedre siden kl. {kl_f}: {liste([n for n, _ in bedre])} har fået {max(x for _, x in bedre)} gode timer mere.")

    # 8) Usikkerhed
    usikre = [r["navn"] for r, d in p_regs if ov(d, primaer)["enighed"] == "lav"]
    if usikre:
        tilfoej(62, "info", f"Kilderne er uenige om regnen i {liste(usikre)} – se de enkelte prognoser og tjek ved næste opdatering.")

    # 9) I morgen bedre eller dårligere end i dag
    if fd == 0 and len(res["dage"]) > 1:
        y1 = res["dage"][1]["ydelser"][0]
        i_dag = sum(ov(d, primaer)["score"] for _, d in p_regs) / len(p_regs)
        imorgen = [(r, r["dage"][1]["y"][y1]["oversigt"]) for r in res["regioner"]
                   if r["dage"][1]["y"][y1]["oversigt"].get("status")]
        if imorgen and y1 == primaer:
            snit = sum(o["score"] for _, o in imorgen) / len(imorgen)
            if snit >= i_dag + 3:
                b = max(imorgen, key=lambda x: x[1]["score"])
                tilfoej(66, "info", f"I morgen ser bedre ud – især {b[0]['navn']}.")
            elif snit <= i_dag - 4:
                tilfoej(66, "info", "I morgen ser dårligere ud – få det vigtigste lavet i dag.")

    fund.sort(key=lambda f: f["prioritet"], reverse=True)
    return fund[:6]


def kompakt(res: dict) -> dict:
    """Mindre udgave, som gemmes til sammenligning ved næste kørsel."""
    return {
        "genereret": res["genereret"],
        "regioner": [
            {"id": r["id"], "dage": [{"dato": d["dato"], "oversigt": {
                k: d["oversigt"].get(k) for k in ("status", "groenne", "score", "regn_sum", "regn_doegn", "vind_max", "stoed_max")}}
                for d in r["dage"]]}
            for r in res["regioner"]
        ],
    }
