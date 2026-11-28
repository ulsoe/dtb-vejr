"""Henter prognoser, analyserer og bygger siden (og evt. morgenmailen).

    python -m dtb_vejr.byg                  # byg site/index.html
    python -m dtb_vejr.byg --mail           # byg og send morgenmail (kræver SMTP_* miljøvariabler)
    python -m dtb_vejr.byg --cron "0 4 * * *"   # bruges af GitHub: stop hvis tidsplanen ikke passer til dansk tid
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import requests
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import analyse, kilder

ROD = Path(__file__).resolve().parent.parent
log = logging.getLogger("dtb_vejr")

FARVER = {"groen": "#1f9d55", "gul": "#f2b705", "roed": "#d93a3a", None: "#c9ced6"}
STATUS_TEKST = {"groen": "Godt", "gul": "Pas på", "roed": "Stop", None: "Ingen data"}
SYMBOL = {"regn": "☂", "vind": "≋", "kulde": "❄"}
ENIGHED = {"hoej": "Høj", "middel": "Middel", "lav": "Lav", "ukendt": "–"}


def laes_cfg() -> dict:
    return yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))


def slot_time(cron: str, nu: datetime) -> int | None:
    """Dansk klokketime (afrundet) for en GitHub-cron i UTC, fx '40 3 * * *' -> 5 om vinteren."""
    try:
        m_utc, h_utc = int(cron.split()[0]), int(cron.split()[1])
    except (IndexError, ValueError):
        return None
    offset = nu.astimezone(analyse.TZ).utcoffset().total_seconds() / 3600
    return round(h_utc + m_utc / 60 + offset) % 24


def dk(x, dec=0):
    if x is None:
        return "–"
    s = f"{x:.{dec}f}"
    return s.replace(".", ",").replace("-", "−")


def naeste_opdatering(cfg, nu) -> str:
    h = nu.astimezone(analyse.TZ).hour
    senere = [t for t in cfg["opdateringer"] if t > h]
    return f"ca. kl. {senere[0]:02d}" if senere else f"i morgen ca. kl. {cfg['opdateringer'][0]:02d}"


def hent_forrige(url: str) -> dict | None:
    if not url:
        return None
    try:
        r = requests.get(url.rstrip("/") + "/data.json", timeout=20)
        if r.ok:
            return r.json()
    except Exception as e:
        log.info("Kunne ikke hente forrige kørsel: %s", e)
    return None


def miljoe() -> Environment:
    env = Environment(loader=FileSystemLoader(ROD / "templates"), autoescape=select_autoescape(["html", "j2"]))
    env.filters["dk"] = dk
    env.globals.update(FARVER=FARVER, STATUS_TEKST=STATUS_TEKST, SYMBOL=SYMBOL, ENIGHED=ENIGHED,
                       KILDER=kilder.KILDER)
    return env


def byg(cfg: dict, nu: datetime, ud: Path, data=None, fejl=None, forrige=None) -> dict:
    punkter = {f"{r['id']}/{i}": p for r in cfg["regioner"] for i, p in enumerate(r["punkter"])}
    if data is None:
        data, fejl = kilder.hent_alle(punkter)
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
        naeste=naeste_opdatering(cfg, nu), antal_kilder=len(kilder.KILDER),
    )
    env = miljoe()
    ud.mkdir(parents=True, exist_ok=True)
    (ud / "index.html").write_text(env.get_template("index.html.j2").render(**ctx), encoding="utf-8")
    (ud / "skaerm").mkdir(exist_ok=True)
    (ud / "skaerm" / "index.html").write_text(env.get_template("skaerm.html.j2").render(**ctx), encoding="utf-8")
    (ud / "data.json").write_text(json.dumps(analyse.kompakt(res), ensure_ascii=False), encoding="utf-8")
    (ud / ".nojekyll").write_text("")
    res["_ctx"] = ctx
    log.info("Side bygget: %s", ud / "index.html")
    return res


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ud", default=str(ROD / "site"))
    ap.add_argument("--mail", action="store_true", help="send morgenmail efter bygning")
    ap.add_argument("--cron", default="", help="GitHub-tidsplanen, der startede kørslen")
    a = ap.parse_args(argv)

    cfg = laes_cfg()
    cfg["side_url"] = os.environ.get("SIDE_URL") or cfg.get("side_url") or ""
    nu = datetime.now(analyse.TZ)
    send_mail = a.mail
    if a.cron:
        h = slot_time(a.cron, nu)
        if h not in cfg["opdateringer"]:
            log.info("Tidsplan %s svarer til kl. %s dansk tid – springes over (sommer/vintertid).", a.cron, h)
            Path(os.environ.get("GITHUB_OUTPUT", os.devnull)).open("a").write("spring_over=true\n")
            return 0
        send_mail = send_mail or h == cfg.get("morgenmail_time")

    res = byg(cfg, nu, Path(a.ud), forrige=hent_forrige(cfg["side_url"]))
    if send_mail:
        from .mail import send
        send(res, cfg, miljoe())
    return 0


if __name__ == "__main__":
    sys.exit(main())
