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


def _min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def i_tidsrum(cfg: dict, nu: datetime) -> bool:
    """Skal en planlagt kørsel opdatere siden nu (dansk tid)?"""
    n = nu.astimezone(analyse.TZ)
    m = n.hour * 60 + n.minute
    return _min(cfg["opdatering"]["fra"]) <= m <= _min(cfg["opdatering"]["til"])


def dk(x, dec=0):
    if x is None:
        return "–"
    s = f"{x:.{dec}f}"
    return s.replace(".", ",").replace("-", "−")


def naeste_opdatering(cfg, nu) -> str:
    """Kørslerne starter kl. xx:10 og xx:40 og er klar ca. 5 min senere."""
    n = nu.astimezone(analyse.TZ)
    m = n.hour * 60 + n.minute
    naeste = next(s for s in range(n.hour * 60 + 15, n.hour * 60 + 120, 30) if s > m)
    fra, til = _min(cfg["opdatering"]["fra"]) + 15, _min(cfg["opdatering"]["til"])
    if naeste > til or m < fra - 45:
        return f"{'i morgen ' if m > fra else ''}ca. kl. {fra // 60:02d}:{fra % 60:02d}"
    return f"ca. kl. {naeste // 60 % 24:02d}:{naeste % 60:02d}"


def hent_json(url: str, navn: str) -> dict | None:
    if not url:
        return None
    try:
        r = requests.get(url.rstrip("/") + "/" + navn, timeout=20)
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
                       KILDER=kilder.KILDER)
    return env


def byg(cfg: dict, nu: datetime, ud: Path, data=None, fejl=None, forrige=None, morgen=None) -> dict:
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
    # Dagens morgenprognose følger med, så senere kørsler kan sige "forværret siden i morges"
    if morgen is not None:
        (ud / "morgen.json").write_text(json.dumps(morgen, ensure_ascii=False), encoding="utf-8")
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
    if a.cron and not i_tidsrum(cfg, nu):
        log.info("Kl. %s dansk tid er uden for opdateringstiden – springes over.", f"{nu:%H:%M}")
        with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
            f.write("spring_over=true\n")
        return 0

    morgen = hent_json(cfg["side_url"], "morgen.json")
    if morgen_i_dag(morgen, nu):
        forrige, behold, foerste = morgen, morgen, False
    else:
        forrige, behold, foerste = hent_json(cfg["side_url"], "data.json"), None, True
    # Dagens første kørsel efter morgenmail_fra sender mailen og bliver dagens morgenprognose
    morgenkoersel = foerste and nu.hour * 60 + nu.minute >= _min(cfg.get("morgenmail_fra", "04:30"))
    send_mail = a.mail or (bool(a.cron) and morgenkoersel)

    res = byg(cfg, nu, Path(a.ud), forrige=forrige, morgen=behold)
    if morgenkoersel:
        (Path(a.ud) / "morgen.json").write_text(json.dumps(analyse.kompakt(res), ensure_ascii=False), encoding="utf-8")
    if send_mail:
        from .mail import send
        send(res, cfg, miljoe())
    return 0


if __name__ == "__main__":
    sys.exit(main())
