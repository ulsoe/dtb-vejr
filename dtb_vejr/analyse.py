"""Lægger kilderne sammen, sætter status pr. time og laver dagens anbefalinger."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Copenhagen")
UGEDAGE = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MAANEDER = ["jan.", "feb.", "marts", "april", "maj", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "dec."]
GROEN, GUL, ROED = "groen", "gul", "roed"
AARSAG = {"vind": "blæst", "regn": "regn", "kulde": "kulde"}


# ---------------------------------------------------------------- hjælpere
def status_for(temp, stoed, regn, regnrisiko, g) -> tuple[str, list[str]]:
    roed, gul = [], []
    if stoed is not None:
        if stoed > g["vindstoed_roed"]:
            roed.append("vind")
        elif stoed >= g["vindstoed_gul"]:
            gul.append("vind")
    if regn is not None:
        if regn >= g["regn_roed"]:
            roed.append("regn")
        elif regn >= g["regn_gul"] or regnrisiko >= 0.5:
            gul.append("regn")
    if temp is not None:
        if temp < g["temp_roed"]:
            roed.append("kulde")
        elif temp < g["temp_gul"]:
            gul.append("kulde")
    if roed:
        return ROED, roed + gul
    if gul:
        return GUL, gul
    return GROEN, []


def laengste(timer: list[dict], ok) -> tuple[int, int] | None:
    """Længste sammenhængende periode (start, slut inkl.) hvor ok(time) er sand."""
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


# ---------------------------------------------------------------- sammenlægning
def _region_kilde_time(data, kilde, punkt_ids, t_utc):
    """En kildes værdi for regionen i én time: værste punkt (middeltemp, maks vind/regn)."""
    vaerdier = [data[kilde].get(p, {}).get(t_utc) for p in punkt_ids]
    vaerdier = [v for v in vaerdier if v]
    if not vaerdier:
        return None
    temps = [v["temp"] for v in vaerdier if v["temp"] is not None]
    return {
        "temp": round(sum(temps) / len(temps), 1) if temps else None,
        "vind": max((v["vind"] or 0) for v in vaerdier),
        "stoed": max((v["stoed"] or 0) for v in vaerdier),
        "regn": max((v["regn"] or 0) for v in vaerdier),
    }


def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(median(xs), 1) if xs else None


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


def analyser(cfg: dict, data: dict, fejl: dict, nu: datetime, forrige: dict | None = None) -> dict:
    nu = nu.astimezone(TZ)
    g = cfg["graenser"]
    fra, til = cfg["arbejdsdag"]["fra"], cfg["arbejdsdag"]["til"]
    kilder = sorted(data)
    idag = nu.date()
    datoer = [idag + timedelta(days=i) for i in range(3)]

    regioner = []
    for reg in cfg["regioner"]:
        pids = [f"{reg['id']}/{i}" for i in range(len(reg["punkter"]))]
        r_ud = {"id": reg["id"], "navn": reg["navn"], "kort": reg.get("kort", reg["navn"]),
                "punkter": [p["navn"] for p in reg["punkter"]], "dage": []}
        for d in datoer:
            timer = []
            for h in range(fra, til + 1):
                t_utc = datetime.combine(d, time(h), TZ).astimezone(ZoneInfo("UTC"))
                pr_kilde = {}
                for k in kilder:
                    v = _region_kilde_time(data, k, pids, t_utc)
                    if v:
                        pr_kilde[k] = v
                n = len(pr_kilde)
                if n == 0:
                    timer.append({"time": h, "n": 0, "status": None, "forbi": d == idag and h < nu.hour})
                    continue
                regnrisiko = sum(1 for v in pr_kilde.values() if v["regn"] >= g["regn_chance"]) / n
                temp = _med(v["temp"] for v in pr_kilde.values())
                vind = _med(v["vind"] for v in pr_kilde.values())
                stoed = _med(v["stoed"] for v in pr_kilde.values())
                regn = round(median(v["regn"] for v in pr_kilde.values()), 1)
                st, aarsager = status_for(temp, stoed, regn, regnrisiko, g)
                timer.append({
                    "time": h, "n": n, "temp": temp, "vind": vind, "stoed": stoed, "regn": regn,
                    "regnrisiko": round(regnrisiko * 100), "status": st, "aarsager": aarsager,
                    "forbi": d == idag and h < nu.hour, "kilder": pr_kilde,
                })
            r_ud["dage"].append({"dato": d.isoformat(), "timer": timer, "oversigt": _oversigt(timer, kilder)})
        regioner.append(r_ud)

    dage = [{"dato": d.isoformat(), "label": dagnavn(d, i), "tekst": dato_tekst(d)} for i, d in enumerate(datoer)]
    fokus = 1 if nu.hour >= 14 else 0
    res = {
        "genereret": nu.isoformat(timespec="minutes"),
        "kilder_ok": kilder,
        "kilder_fejl": fejl,
        "dage": dage,
        "fokusdag": fokus,
        "regioner": regioner,
    }
    res["anbefalinger"] = anbefalinger(res, cfg, forrige)
    return res


def _oversigt(timer: list[dict], kilder: list[str]) -> dict:
    gyldige = [t for t in timer if t["n"] > 0]
    if not gyldige:
        return {"status": None, "n": 0, "score": -999}
    c = Counter(t["status"] for t in gyldige)
    groenne, gule, roede = c[GROEN], c[GUL], c[ROED]
    per_kilde = {}
    for k in kilder:
        vs = [t["kilder"][k] for t in gyldige if k in t["kilder"]]
        if len(vs) >= 0.8 * len(gyldige):
            per_kilde[k] = {
                "regn_sum": round(sum(v["regn"] for v in vs), 1),
                "stoed_max": round(max(v["stoed"] for v in vs), 1),
                "tmax": round(max(v["temp"] for v in vs if v["temp"] is not None), 1),
            }
    if groenne >= 7:
        status = GROEN
    elif groenne + gule >= 5:
        status = GUL
    else:
        status = ROED
    temps = [t["temp"] for t in gyldige if t["temp"] is not None]
    regn_sum = round(sum(t["regn"] for t in gyldige), 1)
    stoed_max = max(t["stoed"] for t in gyldige)
    tmax = max(temps) if temps else 0
    aarsager = Counter(a for t in gyldige if t["status"] == ROED for a in t["aarsager"])
    score = groenne * 2 + gule - regn_sum * 0.5 - max(0, stoed_max - 10) * 0.3 + min(tmax, 12) * 0.1
    return {
        "status": status, "groenne": groenne, "gule": gule, "roede": roede, "n": len(gyldige),
        "vindue": laengste(timer, lambda t: t["status"] == GROEN),
        "vindue_ikke_roed": laengste(timer, lambda t: t["status"] in (GROEN, GUL)),
        "tmin": min(temps) if temps else None, "tmax": tmax,
        "stoed_max": stoed_max, "regn_sum": regn_sum,
        "regnrisiko_max": max(t["regnrisiko"] for t in gyldige),
        "hovedaarsag": aarsager.most_common(1)[0][0] if aarsager else None,
        "enighed": enighed(per_kilde), "per_kilde": per_kilde,
        "kilder_n": max(t["n"] for t in gyldige), "score": round(score, 1),
    }


# ---------------------------------------------------------------- anbefalinger
def _beskriv(ov: dict, fra: int, til: int) -> str:
    dele = []
    v = ov.get("vindue")
    if v and v == (fra, til):
        dele.append("godt arbejdsvejr hele dagen")
    elif v and v[1] - v[0] >= 2:
        dele.append(f"bedst kl. {kl(v[0])}–{kl(v[1] + 1)}")
    elif ov.get("vindue_ikke_roed"):
        v2 = ov["vindue_ikke_roed"]
        dele.append(f"brugbart kl. {kl(v2[0])}–{kl(v2[1] + 1)}")
    dele.append(f"op til {ov['tmax']:.0f} °C")
    dele.append(f"vindstød op til {ov['stoed_max']:.0f} m/s")
    dele.append("tørt" if ov["regnrisiko_max"] < 25 and ov["regn_sum"] < 0.3 else f"regnrisiko op til {ov['regnrisiko_max']} %")
    return ", ".join(dele)


def anbefalinger(res: dict, cfg: dict, forrige: dict | None) -> list[dict]:
    g = cfg["graenser"]
    fra, til = cfg["arbejdsdag"]["fra"], cfg["arbejdsdag"]["til"]
    fd = res["fokusdag"]
    dagtekst = res["dage"][fd]["label"].lower()
    regs = [(r, r["dage"][fd]) for r in res["regioner"] if r["dage"][fd]["oversigt"].get("status")]
    if not regs:
        return [{"type": "advarsel", "prioritet": 100, "tekst": "Ingen prognosedata lige nu – tjek dmi.dk."}]
    fund = []

    def tilfoej(prioritet, typ, tekst):
        fund.append({"prioritet": prioritet, "type": typ, "tekst": tekst})

    # 1) Bedste region(er)
    sorteret = sorted(regs, key=lambda x: x[1]["oversigt"]["score"], reverse=True)
    top_r, top_d = sorteret[0]
    alle_groenne = all(d["oversigt"]["status"] == GROEN for _, d in regs)
    if alle_groenne:
        tilfoej(98, "god", f"Godt arbejdsvejr i hele landet {dagtekst}.")
    naeste = [r["navn"] for r, d in sorteret[1:3] if d["oversigt"]["score"] >= top_d["oversigt"]["score"] - 1.5]
    navne = liste([top_r["navn"]] + naeste)
    tilfoej(100, "god" if top_d["oversigt"]["status"] != ROED else "info",
            f"Bedst {dagtekst}: {navne} – {_beskriv(top_d['oversigt'], fra, til)}.")

    # 2) Regioner der bør undgås
    roede = [(r, d) for r, d in regs if d["oversigt"]["status"] == ROED]
    if roede and not alle_groenne:
        if len(roede) == len(regs):
            grunde = Counter(d["oversigt"]["hovedaarsag"] for _, d in roede).most_common(1)[0][0]
            tilfoej(95, "advarsel", f"Svær dag i hele landet {dagtekst} – mest pga. {AARSAG.get(grunde, grunde)}. Vælg opgaver med kort tid på taget.")
        else:
            pr_aarsag = {}
            for r, d in roede:
                pr_aarsag.setdefault(d["oversigt"]["hovedaarsag"], []).append((r, d))
            for aarsag, lst in pr_aarsag.items():
                ekstra = ""
                if aarsag == "vind":
                    ekstra = f" (stød op til {max(d['oversigt']['stoed_max'] for _, d in lst):.0f} m/s)"
                elif aarsag == "regn":
                    ekstra = f" (op til {max(d['oversigt']['regn_sum'] for _, d in lst):.0f} mm i arbejdstiden)"
                tilfoej(90, "advarsel", f"Undgå {liste([r['navn'] for r, _ in lst])} – {AARSAG.get(aarsag, aarsag)}{ekstra}.")

    # 3) Regn der kommer ind / 4) opklaring
    ankomst, opklaring = {}, {}
    for r, d in regs:
        timer = [t for t in d["timer"] if t["n"] > 0]
        vaad = [t["regn"] >= g["regn_roed"] or t["regnrisiko"] >= 50 for t in timer]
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
        tilfoej(85, "advarsel", f"Regn når {liste(navne_r)} ca. kl. {kl(h)} – læg tagarbejdet før.")
    for h, navne_r in sorted(opklaring.items())[:2]:
        tilfoej(72, "info", f"{liste(navne_r)} tørrer op fra ca. kl. {kl(h)}.")

    # 5) Frost om morgenen (glatte tage)
    frost = {}
    for r, d in regs:
        morgen = [t for t in d["timer"] if t["n"] > 0 and t["time"] <= fra + 3]
        if morgen and min(t["temp"] for t in morgen if t["temp"] is not None) < 0.5:
            op = next((t["time"] for t in d["timer"] if t["n"] > 0 and t["temp"] is not None and t["temp"] >= 1.0), None)
            frost[r["navn"]] = op
    if frost:
        op_tider = [h for h in frost.values() if h is not None]
        hvornaar = f" indtil ca. kl. {kl(max(op_tider))}" if op_tider and len(op_tider) == len(frost) else " det meste af dagen"
        tilfoej(82, "advarsel", f"Frost om morgenen i {liste(list(frost))} – risiko for glatte tage{hvornaar}.")

    # 5b) Imprægnering/maling kræver varme og tørvejr
    imp = g.get("impraegnering_temp")
    if imp is not None:
        mulige = []
        for r, d in regs:
            v = laengste(d["timer"], lambda t: t["n"] > 0 and t["temp"] is not None and t["temp"] >= imp
                         and t["regn"] < g["regn_gul"] and t["regnrisiko"] < 50)
            if v and v[1] - v[0] >= 2:
                mulige.append((r["navn"], v))
        if not mulige:
            tilfoej(70, "info", f"For koldt eller vådt til imprægnering og maling {dagtekst} (kræver mindst {imp:.0f} °C og tørvejr).")
        elif len(mulige) < len(regs):
            tekst = liste([f"{n} (kl. {kl(v[0])}–{kl(v[1] + 1)})" for n, v in mulige[:3]])
            tilfoej(70, "info", f"Imprægnering og maling er kun mulig i {tekst}.")

    # 6) Ændring siden sidste kørsel
    if forrige:
        dato = res["dage"][fd]["dato"]
        gamle = {}
        for r in forrige.get("regioner", []):
            for d in r.get("dage", []):
                if d.get("dato") == dato and d.get("oversigt", {}).get("status"):
                    gamle[r["id"]] = d["oversigt"]["groenne"]
        bedre, vaerre = [], []
        for r, d in regs:
            if r["id"] in gamle:
                diff = d["oversigt"]["groenne"] - gamle[r["id"]]
                if diff >= 3:
                    bedre.append((r["navn"], diff))
                elif diff <= -3:
                    vaerre.append((r["navn"], -diff))
        kl_f = forrige.get("genereret", "")[11:16]
        if vaerre:
            tilfoej(88, "advarsel", f"Forværret siden kl. {kl_f}: {liste([n for n, _ in vaerre])} har mistet {max(x for _, x in vaerre)} gode timer.")
        if bedre:
            tilfoej(76, "god", f"Bedre siden kl. {kl_f}: {liste([n for n, _ in bedre])} har fået {max(x for _, x in bedre)} gode timer mere.")

    # 7) Usikkerhed
    usikre = [r["navn"] for r, d in regs if d["oversigt"]["enighed"] == "lav"]
    if usikre:
        tilfoej(62, "info", f"Kilderne er uenige om {liste(usikre)} – se de enkelte prognoser og tjek ved næste opdatering.")

    # 8) I morgen bedre end i dag
    if fd == 0 and len(res["dage"]) > 1:
        i_dag = sum(d["oversigt"]["score"] for _, d in regs) / len(regs)
        imorgen = [(r, r["dage"][1]["oversigt"]) for r in res["regioner"] if r["dage"][1]["oversigt"].get("status")]
        if imorgen:
            snit = sum(o["score"] for _, o in imorgen) / len(imorgen)
            if snit >= i_dag + 3:
                b = max(imorgen, key=lambda x: x[1]["score"])
                tilfoej(66, "info", f"I morgen ser bedre ud – især {b[0]['navn']}.")
            elif snit <= i_dag - 4:
                tilfoej(66, "info", "I morgen ser dårligere ud – få det vigtigste lavet i dag.")

    fund.sort(key=lambda f: f["prioritet"], reverse=True)
    return fund[:4]


def kompakt(res: dict) -> dict:
    """Mindre udgave, som gemmes til sammenligning ved næste kørsel."""
    return {
        "genereret": res["genereret"],
        "regioner": [
            {"id": r["id"], "dage": [{"dato": d["dato"], "oversigt": {
                k: d["oversigt"].get(k) for k in ("status", "groenne", "score", "regn_sum", "stoed_max")}}
                for d in r["dage"]]}
            for r in res["regioner"]
        ],
    }
