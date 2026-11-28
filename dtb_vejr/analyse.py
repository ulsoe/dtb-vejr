"""Lægger kilderne sammen, sætter status pr. time og laver dagens anbefalinger."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Copenhagen")
UTC = ZoneInfo("UTC")
UGEDAGE = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MAANEDER = ["jan.", "feb.", "marts", "april", "maj", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "dec."]
GROEN, GUL, ROED = "groen", "gul", "roed"
AARSAG = {"vind": "hård blæst", "regn": "meget regn", "kulde": "frost"}


# ---------------------------------------------------------------- hjælpere
def status_for(temp, stoed, regn, regnrisiko, g) -> tuple[str, list[str]]:
    """Grøn: tørt, mindst temp_gul °C, vind under vindstoed_gul. Rød: meget regn, frost, hård blæst."""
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


# ---------------------------------------------------------------- sammenlægning
def _region_kilde_time(data, kilde, punkt_ids, t_utc):
    """En kildes værdi for regionen i én time.
    Status bruger det værste punkt (maks vind/regn); nedbørssummer bruger gennemsnittet af punkterne."""
    vaerdier = [data[kilde].get(p, {}).get(t_utc) for p in punkt_ids]
    vaerdier = [v for v in vaerdier if v]
    if not vaerdier:
        return None
    temps = [v["temp"] for v in vaerdier if v["temp"] is not None]
    regn = [(v["regn"] or 0) for v in vaerdier]
    return {
        "temp": round(sum(temps) / len(temps), 1) if temps else None,
        "vind": max((v["vind"] or 0) for v in vaerdier),
        "stoed": max((v["stoed"] or 0) for v in vaerdier),
        "regn": max(regn),
        "regn_snit": sum(regn) / len(regn),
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


def _er_vaad(t, g) -> bool:
    return t["regn"] >= g["regn_gul"] or t["regnrisiko"] >= 50


def forloeb(timer: list[dict], g: dict, til: int) -> str:
    """Kort tekst om, hvordan regnen udvikler sig hen over arbejdsdagen."""
    ts = [t for t in timer if t["n"] > 0]
    if not ts:
        return ""
    segs = []  # (vaad, fra_time, til_time_eksklusiv)
    for t in ts:
        v = _er_vaad(t, g)
        if segs and segs[-1][0] == v:
            segs[-1][2] = t["time"] + 1
        else:
            segs.append([v, t["time"], t["time"] + 1])
    if len(segs) == 1:
        if segs[0][0]:
            return "Regn eller byger hele dagen"
        risiko = max(t["regnrisiko"] for t in ts)
        return "Tørt hele dagen" + (" (lille risiko for byger)" if risiko >= 25 else "")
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


def koersel(timer: list[dict], d: date, cfg: dict, koretider: dict | None, pids: list[str], nu: datetime) -> dict | None:
    """Hvornår skal holdet køre fra basen for at nå det bedste vindue i regionen?"""
    if not koretider:
        return None
    minutter = [koretider["minutter"][p] for p in pids if p in koretider.get("minutter", {})]
    if not minutter:
        return None
    korer = round(sum(minutter) / len(minutter) * (1 + cfg.get("koretid_tillaeg", 0) / 100))
    th, tm = (int(x) for x in cfg.get("tidligste_afgang", "05:30").split(":"))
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
    g = cfg["graenser"]
    # 1) grønt vindue, 2) tørt vindue (fx koldt men tørt), 3) ikke-rødt vindue med byger
    vindue, typ = laengste(brugbare, lambda t: t["status"] == GROEN), GROEN
    if not vindue or vindue[1] - vindue[0] < 1:
        v2 = laengste(brugbare, lambda t: t["status"] != ROED and not _er_vaad(t, g))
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
               "type": typ, "timer": vindue[1] + 1 - start / 60})
    return ud


def analyser(cfg: dict, data: dict, fejl: dict, nu: datetime, forrige: dict | None = None,
             koretider: dict | None = None) -> dict:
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
            timer, doegn = [], {k: [] for k in kilder}
            for h in range(24):
                t_utc = datetime.combine(d, time(h), TZ).astimezone(UTC)
                pr_kilde = {}
                for k in kilder:
                    v = _region_kilde_time(data, k, pids, t_utc)
                    if v:
                        pr_kilde[k] = v
                        doegn[k].append(v["regn_snit"])
                if not fra <= h <= til:
                    continue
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
            # Døgnnedbør: kun kilder, der dækker næsten hele døgnet
            doegn_sum = [sum(v) for v in doegn.values() if len(v) >= 20]
            ov = _oversigt(timer, kilder, g)
            ov["regn_doegn"] = round(median(doegn_sum), 1) if doegn_sum else None
            ov["forloeb"] = forloeb(timer, g, til)
            ov["koersel"] = koersel(timer, d, cfg, koretider, pids, nu)
            ov["score"] = _score(ov)
            r_ud["dage"].append({"dato": d.isoformat(), "timer": timer, "oversigt": ov})
        regioner.append(r_ud)

    dage = [{"dato": d.isoformat(), "label": dagnavn(d, i), "tekst": dato_tekst(d)} for i, d in enumerate(datoer)]
    fokus = 1 if nu.hour >= 14 else 0
    res = {
        "genereret": nu.isoformat(timespec="minutes"),
        "kilder_ok": kilder,
        "kilder_fejl": fejl,
        "dage": dage,
        "fokusdag": fokus,
        "base": cfg.get("base", {}).get("navn") if koretider else None,
        "regioner": regioner,
    }
    res["anbefalinger"] = anbefalinger(res, cfg, forrige)
    return res


def _oversigt(timer: list[dict], kilder: list[str], g: dict) -> dict:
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
    if groenne >= 7:
        status = GROEN
    elif groenne + gule >= 5:
        status = GUL
    else:
        status = ROED
    temps = [t["temp"] for t in gyldige if t["temp"] is not None]
    # Nedbør i arbejdstiden: median af kildernes summer (mere robust end summen af medianer)
    summer = [v["regn_sum"] for v in per_kilde.values()]
    regn_sum = round(median(summer), 1) if summer else round(sum(t["regn"] for t in gyldige), 1)
    aarsager = Counter(a for t in gyldige if t["status"] == ROED for a in t["aarsager"])
    return {
        "status": status, "groenne": groenne, "gule": gule, "roede": roede, "n": len(gyldige),
        "vindue": laengste(timer, lambda t: t["status"] == GROEN),
        "vindue_ikke_roed": laengste(timer, lambda t: t["status"] in (GROEN, GUL)),
        "tmin": min(temps) if temps else None, "tmax": max(temps) if temps else 0,
        "stoed_max": max(t["stoed"] for t in gyldige), "regn_sum": regn_sum,
        "regnrisiko_max": max(t["regnrisiko"] for t in gyldige),
        # Andel af kilderne, der venter mindst 0,5 mm i arbejdstiden
        "regnchance": round(100 * sum(1 for s in summer if s >= 0.5) / len(summer)) if summer else None,
        "hovedaarsag": aarsager.most_common(1)[0][0] if aarsager else None,
        "enighed": enighed(per_kilde), "per_kilde": per_kilde,
        "kilder_n": max(t["n"] for t in gyldige),
    }


def _score(ov: dict) -> float:
    """Hvor godt er dagen til algebehandling – inkl. køretid fra basen, hvis den kendes."""
    if not ov.get("status"):
        return -999
    k = ov.get("koersel")
    groenne, gule = (k["groenne"], k["gule"]) if k else (ov["groenne"], ov["gule"])
    score = (groenne * 2 + gule * 0.5 - ov["regn_sum"] * 0.7 - max(0, ov["stoed_max"] - 12) * 0.3
             + min(ov["tmax"], 10) * 0.1)
    return round(score, 1)


# ---------------------------------------------------------------- anbefalinger
def _rute(ov: dict, base: str | None) -> str:
    k = ov.get("koersel")
    if not k or not base:
        return ""
    if k.get("ingen"):
        return f" Ingen brugbare timer efter {k['korer']} kørsel fra {base}."
    godt = {GROEN: "godt vejr", "toert": "tørt", GUL: "brugbart (byger)"}[k["type"]]
    return f" Kør fra {base} kl. {k['afgang']} (ca. {k['korer']}), fremme {k['ankomst']}, {godt} til kl. {k['til']}."


def anbefalinger(res: dict, cfg: dict, forrige: dict | None) -> list[dict]:
    g = cfg["graenser"]
    fd = res["fokusdag"]
    base = res.get("base")
    dagtekst = res["dage"][fd]["label"].lower()
    regs = [(r, r["dage"][fd]) for r in res["regioner"] if r["dage"][fd]["oversigt"].get("status")]
    if not regs:
        return [{"type": "advarsel", "prioritet": 100, "tekst": "Ingen prognosedata lige nu – tjek dmi.dk."}]
    fund = []

    def tilfoej(prioritet, typ, tekst):
        fund.append({"prioritet": prioritet, "type": typ, "tekst": tekst})

    def temp_tekst(o):
        def gr(x):
            return f"{x:.0f}".replace("-", "−")
        return f"{gr(o['tmin'])} til {gr(o['tmax'])} °C" if o["tmin"] is not None else ""

    # 1) Bedste sted at køre hen (vejr gennem hele dagen + køretid)
    sorteret = sorted(regs, key=lambda x: x[1]["oversigt"]["score"], reverse=True)
    top_r, top_d = sorteret[0]
    o = top_d["oversigt"]
    alle_groenne = all(d["oversigt"]["status"] == GROEN for _, d in regs)
    doegn = f", ca. {mm(o['regn_doegn'])} i døgnet" if o.get("regn_doegn") is not None else ""
    tilfoej(100, "god" if o["status"] != ROED else "info",
            f"Bedst {dagtekst}: {top_r['navn']} – {o['forloeb'].lower()}, {temp_tekst(o)}, "
            f"vindstød op til {o['stoed_max']:.0f} m/s{doegn}.{_rute(o, base)}")

    # 2) Mindst regn i løbet af arbejdsdagen
    toerst = sorted(regs, key=lambda x: (x[1]["oversigt"]["regn_sum"], -x[1]["oversigt"]["score"]))
    if all(d["oversigt"]["regn_sum"] < 0.2 for _, d in regs):
        tilfoej(97, "god", f"Tørvejr i hele landet {dagtekst} i arbejdstiden.")
    else:
        tre = [f"{r['navn']} {mm(d['oversigt']['regn_sum'])}" for r, d in toerst[:3]]
        vaadest = toerst[-1]
        tilfoej(96, "info", f"Mindst regn kl. {kl(cfg['arbejdsdag']['fra'])}–{kl(cfg['arbejdsdag']['til'] + 1)}: "
                f"{liste(tre)}. Mest: {vaadest[0]['navn']} {mm(vaadest[1]['oversigt']['regn_sum'])}.")

    # 3) Lokalt – den landsdel basen ligger i (kortest køretid)
    if base:
        lokal = min(regs, key=lambda x: (x[1]["oversigt"].get("koersel") or {}).get("korer_min", 9999))
        if lokal[0]["id"] != top_r["id"]:
            lo = lokal[1]["oversigt"]
            tilfoej(93, "info", f"Tæt på {base} ({lokal[0]['navn']}): {lo['forloeb'].lower()}, "
                    f"{mm(lo['regn_sum'])} i arbejdstiden.{_rute(lo, base)}")

    # 4) Landsdele der bør undgås
    roede = [(r, d) for r, d in regs if d["oversigt"]["status"] == ROED]
    if roede and not alle_groenne:
        if len(roede) == len(regs):
            grund = Counter(d["oversigt"]["hovedaarsag"] for _, d in roede).most_common(1)[0][0]
            tilfoej(95, "advarsel", f"Svær dag i hele landet {dagtekst} – mest pga. {AARSAG.get(grund, 'vejret')}. "
                    "Vælg opgaver med kort tid på taget.")
        else:
            pr_aarsag = {}
            for r, d in roede:
                pr_aarsag.setdefault(d["oversigt"]["hovedaarsag"], []).append((r, d))
            for aarsag, lst in pr_aarsag.items():
                ekstra = ""
                if aarsag == "vind":
                    ekstra = f" (stød op til {max(d['oversigt']['stoed_max'] for _, d in lst):.0f} m/s)"
                elif aarsag == "regn":
                    ekstra = f" (op til {mm(max(d['oversigt']['regn_sum'] for _, d in lst))} i arbejdstiden)"
                tilfoej(90, "advarsel", f"Undgå {liste([r['navn'] for r, _ in lst])} – {AARSAG.get(aarsag, 'vejret')}{ekstra}.")

    # 5) Regn der kommer ind / opklaring
    ankomst, opklaring = {}, {}
    for r, d in regs:
        timer = [t for t in d["timer"] if t["n"] > 0]
        vaad = [t["regn"] >= g["regn_gul"] and t["regnrisiko"] >= 50 for t in timer]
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
        tilfoej(85, "advarsel", f"Regn når {liste(navne_r)} ca. kl. {kl(h)} – læg algebehandlingen før.")
    for h, navne_r in sorted(opklaring.items())[:2]:
        tilfoej(74, "info", f"{liste(navne_r)} tørrer op fra ca. kl. {kl(h)}.")

    # 6) Frost om morgenen (glatte tage)
    frost = {}
    for r, d in regs:
        morgen = [t for t in d["timer"] if t["n"] > 0 and t["temp"] is not None and t["time"] <= cfg["arbejdsdag"]["fra"] + 3]
        if morgen and min(t["temp"] for t in morgen) < 0.5:
            frost[r["navn"]] = next((t["time"] for t in d["timer"] if t["n"] > 0 and t["temp"] is not None and t["temp"] >= 1.0), None)
    if frost:
        op = [h for h in frost.values() if h is not None]
        hvornaar = f" indtil ca. kl. {kl(max(op))}" if op and len(op) == len(frost) else " det meste af dagen"
        tilfoej(82, "advarsel", f"Frost om morgenen i {liste(list(frost))} – risiko for glatte tage{hvornaar}.")

    # 7) Ændring siden sidste kørsel
    if forrige:
        dato = res["dage"][fd]["dato"]
        gamle = {}
        for r in forrige.get("regioner", []):
            for d in r.get("dage", []):
                if d.get("dato") == dato and d.get("oversigt", {}).get("status"):
                    gamle[r["id"]] = d["oversigt"]
        bedre, vaerre = [], []
        for r, d in regs:
            if r["id"] in gamle:
                diff = d["oversigt"]["groenne"] - gamle[r["id"]]["groenne"]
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
    usikre = [r["navn"] for r, d in regs if d["oversigt"]["enighed"] == "lav"]
    if usikre:
        tilfoej(62, "info", f"Kilderne er uenige om regnen i {liste(usikre)} – se de enkelte prognoser og tjek ved næste opdatering.")

    # 9) I morgen bedre eller dårligere end i dag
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
    return fund[:5]


def kompakt(res: dict) -> dict:
    """Mindre udgave, som gemmes til sammenligning ved næste kørsel."""
    return {
        "genereret": res["genereret"],
        "regioner": [
            {"id": r["id"], "dage": [{"dato": d["dato"], "oversigt": {
                k: d["oversigt"].get(k) for k in ("status", "groenne", "score", "regn_sum", "regn_doegn", "stoed_max")}}
                for d in r["dage"]]}
            for r in res["regioner"]
        ],
    }
