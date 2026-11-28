"""Morgenmail via SMTP. Aktiveres kun, når SMTP-oplysningerne findes som miljøvariabler:

SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASS, MAIL_FRA, MAIL_TIL (kommasepareret)
"""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

log = logging.getLogger(__name__)


def send(res: dict, cfg: dict, env) -> bool:
    noegler = ["SMTP_HOST", "SMTP_USER", "SMTP_PASS", "MAIL_FRA", "MAIL_TIL"]
    mangler = [k for k in noegler if not os.environ.get(k)]
    if mangler:
        log.warning("Morgenmail springes over – mangler: %s", ", ".join(mangler))
        return False
    ctx = res["_ctx"]
    html = env.get_template("mail.html.j2").render(**ctx)
    fd = res["dage"][res["fokusdag"]]
    top = res["anbefalinger"][0]["tekst"] if res["anbefalinger"] else ""
    tekst = "\n".join(["DTB Vejr – " + fd["label"] + ", " + fd["tekst"], ""]
                      + ["• " + a["tekst"] for a in res["anbefalinger"]]
                      + ["", "Se kort og detaljer: " + (ctx["side_url"] or "(link mangler)")])

    msg = EmailMessage()
    msg["Subject"] = f"DTB Vejr {fd['tekst']}: {top[:90]}"
    msg["From"] = os.environ["MAIL_FRA"]
    modtagere = [m.strip() for m in os.environ["MAIL_TIL"].split(",") if m.strip()]
    msg["To"] = os.environ["MAIL_FRA"]
    msg["Bcc"] = ", ".join(modtagere)
    msg.set_content(tekst)
    msg.add_alternative(html, subtype="html")

    port = int(os.environ.get("SMTP_PORT") or 587)
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=60) as s:
        s.starttls()
        s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
        s.send_message(msg)
    log.info("Morgenmail sendt til %d modtagere", len(modtagere))
    return True
