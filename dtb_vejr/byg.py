"""Henter prognoser, analyserer og bygger siden – og sender morgen- og middagsmail.

    python -m dtb_vejr.byg                  # byg site/index.html
    python -m dtb_vejr.byg --mail           # byg og send mail for dagen i fokus (test)
    python -m dtb_vejr.byg --mail-imorgen   # byg og send planen for i morgen (test)
    python -m dtb_vejr.byg --testmail       # send begge planer KUN til afsenderen (MAIL_FRA)
    python -m dtb_vejr.byg --cron "0 4 * * *"   # bruges af GitHub: stop hvis tidsplanen ikke passer til dansk tid

Planlagte kørsler sender selv:
- morgenmail (plan for i dag) ved dagens første kørsel efter morgenmail_fra
- middagsmail (plan for i morgen) ved dagens første kørsel efter middagsmail_fra
Hvilke mails der er sendt i dag, gemmes i site/mail.json, så de ikke sendes to gange.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import analyse, kilder

ROD = Path(__file__).resolve().parent.parent
log = logging.getLogger("dtb_vejr")

FARVER = {"groen": "#1f9d55", "gul": "#f2b705", "roed": "#d93a3a", None: "#c9ced6"}
STATUS_TEKST = {"groen": "Godt", "gul": "Pas på", "roed": "Stop", None: "Ingen data"}
SYMBOL = {"regn": "☂", "regn_snart": "☂", "vind": "≋", "kulde": "❄", "frost": "❄", "nattefrost": "◐", "tagfrost": "❄", "fugt": "∿"}
ENIGHED = {"hoej": "Høj", "middel": "Middel", "lav": "Lav", "ukendt": "–"}


def laes_cfg() -> dict:
    return yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))


def _min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def passer_tidsplan(cfg: dict, cron: str, nu: datetime) -> bool:
    """Passer GitHub-tidsplanen (UTC) til dansk tid i dag? Der ligger én for vinter- og én for sommertid.
    Afgøres ud fra tidsplanen og ikke klokken, så en forsinket kørsel ikke springes over."""
    try:
        timer_utc = [int(h) for h in cron.split()[1].split(",")]
    except (IndexError, ValueError):
        return False
    offset = int(nu.astimezone(analyse.TZ).utcoffset().total_seconds() // 3600)
    if not {(h + offset) % 24 for h in timer_utc} <= set(cfg["opdateringer"]):
        return False
    # GitHub kan forsinke kørsler i timevis – mere end 1,5 time efter et tidspunkt er de for gamle
    n = nu.astimezone(analyse.TZ)
    m = n.hour * 60 + n.minute
    return any(0 <= m - h * 60 <= 90 for h in cfg["opdateringer"])


def dk(x, dec=0):
    if x is None:
        return "–"
    s = f"{x:.{dec}f}"
    return s.replace(".", ",").replace("-", "−")


def naeste_opdatering(cfg, nu) -> str:
    """Kørslerne starter på hel time og er klar ca. 5 min senere."""
    n = nu.astimezone(analyse.TZ)
    m = n.hour * 60 + n.minute
    senere = [h for h in sorted(cfg["opdateringer"]) if h * 60 > m]  # ikke den kørsel, der er i gang
    if senere:
        return f"ca. kl. {senere[0]:02d}:05"
    return f"i morgen ca. kl. {min(cfg['opdateringer']):02d}:05"


def hent_json(url: str, navn: str) -> dict | None:
    if not url:
        return None
    try:
        # GitHub Pages cacher filerne i op til 10 min – uden cache-brud kan en gammel mail.json give dobbeltmails
        r = requests.get(url.rstrip("/") + "/" + navn, params={"_": int(datetime.now().timestamp())},
                         headers={"Cache-Control": "no-cache"}, timeout=20)
        if r.ok:
            return r.json()
    except Exception as e:
        log.info("Kunne ikke hente %s: %s", navn, e)
    return None


def morgen_i_dag(morgen: dict | None, nu: datetime) -> bool:
    return bool(morgen) and morgen.get("genereret", "")[:10] == nu.astimezone(analyse.TZ).date().isoformat()


def miljoe() -> Environment:
    env = Environment(loader=FileSystemLoader(ROD / "templates"), autoescape=select_autoescape(["html", "j2"]))
    env.filters["dk"] = dk
    env.globals.update(FARVER=FARVER, STATUS_TEKST=STATUS_TEKST, SYMBOL=SYMBOL, ENIGHED=ENIGHED,
                       KILDER=kilder.KILDER, frost_tekst=analyse.frost_tekst)
    return env


def byg(cfg: dict, nu: datetime, ud: Path, data=None, fejl=None, forrige=None, morgen=None) -> dict:
    punkter = {f"{r['id']}/{i}": p for r in cfg["regioner"] for i, p in enumerate(r["punkter"])}
    if data is None:
        data, fejl = kilder.hent_alle(punkter, cfg.get("kilder"))
    if not data:
        raise SystemExit("Ingen kilder svarede – siden opdateres ikke denne gang.")
    kt_fil = ROD / "assets" / "koretider.json"
    koretider = json.loads(kt_fil.read_text(encoding="utf-8")) if kt_fil.exists() else None
    res = analyse.analyser(cfg, data, fejl or {}, nu, forrige, koretider)
    kort = json.loads((ROD / "assets" / "danmark_regioner.json").read_text(encoding="utf-8"))
    nu_dk = nu.astimezone(analyse.TZ)
    ctx = dict(
        res=res, cfg=cfg, kort=kort, side_url=cfg.get("side_url") or "",
        opdateret=f"{analyse.dato_tekst(nu_dk.date())} kl. {nu_dk:%H:%M}",
        naeste=naeste_opdatering(cfg, nu), antal_kilder=len(cfg.get("kilder") or kilder.KILDER),
        aktive_kilder=cfg.get("kilder") or list(kilder.KILDER),
    )
    env = miljoe()
    ud.mkdir(parents=True, exist_ok=True)
    (ud / "index.html").write_text(env.get_template("index.html.j2").render(**ctx), encoding="utf-8")
    (ud / "skaerm").mkdir(exist_ok=True)
    (ud / "skaerm" / "index.html").write_text(env.get_template("skaerm.html.j2").render(**ctx), encoding="utf-8")
    (ud / "data.json").write_text(json.dumps(analyse.kompakt(res), ensure_ascii=False), encoding="utf-8")
    # Dagens morgenprognose følger med, så senere kørsler kan sige "forværret siden i morges"
    if morgen is not None:
        (ud / "morgen.json").write_text(json.dumps(morgen, ensure_ascii=False), encoding="utf-8")
    (ud / ".nojekyll").write_text("")
    res["_ctx"] = ctx
    log.info("Side bygget: %s", ud / "index.html")
    return res


def mail_udgave(res: dict, cfg: dict, fd: int, forrige: dict | None = None) -> dict:
    """Kopi af resultatet med fokus på dag `fd` (0 = i dag, 1 = i morgen) til mailen."""
    ny = dict(res, fokusdag=fd, anbefalinger=analyse.anbefalinger(res, cfg, forrige if fd == 0 else None, fd))
    ny["_ctx"] = dict(res["_ctx"], res=ny, plan_for=res["dage"][fd]["label"].lower())
    return ny


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ud", default=str(ROD / "site"))
    ap.add_argument("--mail", action="store_true", help="send mail for dagen i fokus efter bygning")
    ap.add_argument("--mail-imorgen", action="store_true", help="send planen for i morgen efter bygning")
    ap.add_argument("--testmail", action="store_true", help="send begge planer kun til afsenderen")
    ap.add_argument("--planlagt", action="store_true", help="startet af planlæggeren (som en planlagt kørsel)")
    ap.add_argument("--cron", default="", help="GitHub-tidsplanen, der startede kørslen")
    a = ap.parse_args(argv)

    cfg = laes_cfg()
    cfg["side_url"] = os.environ.get("SIDE_URL") or cfg.get("side_url") or ""
    nu = datetime.now(analyse.TZ)
    if a.cron and not passer_tidsplan(cfg, a.cron, nu):
        log.info("Tidsplanen %s hører til den anden af sommer-/vintertid – springes over.", a.cron)
        with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
            f.write("spring_over=true\n")
        return 0

    morgen = hent_json(cfg["side_url"], "morgen.json")
    if morgen_i_dag(morgen, nu):
        forrige, behold, foerste = morgen, morgen, False
    else:
        forrige, behold, foerste = hent_json(cfg["side_url"], "data.json"), None, True
    m = nu.hour * 60 + nu.minute
    morgenkoersel = foerste and m >= _min(cfg.get("morgenmail_fra", "04:30"))

    # Hvilke mails er allerede sendt i dag?
    idag = nu.date().isoformat()
    sendt = hent_json(cfg["side_url"], "mail.json") or {}
    planlagt = bool(a.cron) or a.planlagt
    # Mails kun på arbejdsdage; planen for i morgen kun, når i morgen også er en arbejdsdag (ikke fredag)
    ugedage = cfg.get("mail_ugedage", [0, 1, 2, 3, 4])
    idag_ok = nu.weekday() in ugedage
    imorgen_ok = idag_ok and (nu + timedelta(days=1)).weekday() in ugedage
    morgenmail = a.mail or (planlagt and idag_ok and sendt.get("morgen") != idag
                            and _min(cfg.get("morgenmail_fra", "04:30")) <= m < _min(cfg.get("morgenmail_til", "09:00")))
    middagsmail = a.mail_imorgen or (planlagt and imorgen_ok and sendt.get("middag") != idag
                                     and m >= _min(cfg.get("middagsmail_fra", "11:00")))

    if not cfg.get("automatisk_mail", True):  # pause: kun mails, der startes i hånden
        morgenmail, middagsmail = a.mail, a.mail_imorgen
    if a.testmail:  # kun til testmodtageren (ellers afsenderen), og det registreres ikke som sendt
        os.environ["MAIL_TIL"] = os.environ.get("MAIL_TEST_TIL") or os.environ.get("MAIL_FRA", "")
        a.mail = a.mail_imorgen = True
        morgenmail = middagsmail = True

    ud = Path(a.ud)
    res = byg(cfg, nu, ud, forrige=forrige, morgen=behold)
    if morgenkoersel:
        (ud / "morgen.json").write_text(json.dumps(analyse.kompakt(res), ensure_ascii=False), encoding="utf-8")

    from .mail import send as _send
    env = miljoe()

    def send(*args, **kw):  # en mailfejl må ikke forhindre, at siden bliver opdateret
        try:
            return _send(*args, **kw)
        except Exception as e:
            log.error("Mail kunne ikke sendes: %s", e)
            return False
    test = "[TEST] " if a.testmail else ""
    if morgenmail and send(mail_udgave(res, cfg, 0, forrige), cfg, env, emne_start=test + "DTB Vejr") and not a.testmail:
        sendt["morgen"] = idag
    if middagsmail and send(mail_udgave(res, cfg, 1), cfg, env, emne_start=test + "DTB Vejr – plan for i morgen") and not a.testmail:
        sendt["middag"] = idag
    (ud / "mail.json").write_text(json.dumps(sendt), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
