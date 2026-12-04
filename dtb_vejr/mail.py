"""Morgenmail. Sendes via Microsoft Graph (Microsoft 365) – eller SMTP som reserve.

Miljøvariabler (GitHub secrets):
    MAIL_FRA, MAIL_TIL (kommasepareret)
    Graph:  GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET   (app med Mail.Send-tilladelse)
    SMTP:   SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASS
"""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

import requests

log = logging.getLogger(__name__)


def _indhold(res: dict, env, emne_start: str = "DTB Vejr") -> tuple[str, str, str]:
    ctx = res["_ctx"]
    html = env.get_template("mail.html.j2").render(**ctx)
    fd = res["dage"][res["fokusdag"]]
    top = res["anbefalinger"][0]["tekst"] if res["anbefalinger"] else ""
    emne = f"{emne_start} {fd['tekst']}: {top[:90]}"
    tekst = "\n".join(["DTB Vejr – " + fd["label"] + ", " + fd["tekst"],
                       "Vejrudsigten: " + (ctx["side_url"] or "(link mangler)"), ""]
                      + ["• " + a["tekst"] for a in res["anbefalinger"]]
                      + ["", "Se kort og detaljer: " + (ctx["side_url"] or "(link mangler)")])
    return emne, html, tekst


def _send_graph(fra: str, til: list[str], emne: str, html: str) -> None:
    tenant = os.environ["GRAPH_TENANT_ID"]
    tok = requests.post(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        data={"grant_type": "client_credentials", "client_id": os.environ["GRAPH_CLIENT_ID"],
              "client_secret": os.environ["GRAPH_CLIENT_SECRET"], "scope": "https://graph.microsoft.com/.default"},
        timeout=30,
    )
    tok.raise_for_status()
    r = requests.post(
        f"https://graph.microsoft.com/v1.0/users/{fra}/sendMail",
        headers={"Authorization": "Bearer " + tok.json()["access_token"]},
        json={"message": {
            "subject": emne,
            "body": {"contentType": "HTML", "content": html},
            "toRecipients": [{"emailAddress": {"address": a}} for a in til],
        }, "saveToSentItems": True},
        timeout=60,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"Graph sendMail fejlede: HTTP {r.status_code} {r.text[:300]}")


def _send_smtp(fra: str, til: list[str], emne: str, html: str, tekst: str) -> None:
    msg = EmailMessage()
    # Afsendernavn i indbakken (ellers viser Gmail kontonavnet "Faktura.dtb"), plus Date og Message-ID,
    # som spamfiltre forventer
    navn = os.environ.get("MAIL_NAVN") or "DTB Vejr"
    msg["Subject"], msg["From"], msg["To"] = emne, formataddr((navn, fra)), ", ".join(til)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=fra.split("@")[-1] if "@" in fra else None)
    msg.set_content(tekst)
    msg.add_alternative(html, subtype="html")
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT") or 587), timeout=60) as s:
        s.starttls()
        s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
        s.send_message(msg)


def send(res: dict, cfg: dict, env, emne_start: str = "DTB Vejr") -> bool:
    fra = os.environ.get("MAIL_FRA", "").strip()
    til = [m.strip() for m in os.environ.get("MAIL_TIL", "").split(",") if m.strip()]
    graph = all(os.environ.get(k) for k in ("GRAPH_TENANT_ID", "GRAPH_CLIENT_ID", "GRAPH_CLIENT_SECRET"))
    smtp = all(os.environ.get(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS"))
    if not (fra and til and (graph or smtp)):
        log.warning("Mail springes over – mangler afsender, modtagere eller adgang (Graph/SMTP).")
        return False
    emne, html, tekst = _indhold(res, env, emne_start)
    if graph:
        _send_graph(fra, til, emne, html)
    else:
        _send_smtp(fra, til, emne, html, tekst)
    log.info("Mail sendt til %d modtagere via %s", len(til), "Graph" if graph else "SMTP")
    return True


def send_fejl(tekst: str) -> bool:
    """Kort fejlbesked til testmodtageren (MAIL_TEST_TIL), når en kørsel fejler."""
    fra = os.environ.get("MAIL_FRA", "").strip()
    til = [m.strip() for m in (os.environ.get("MAIL_TEST_TIL") or fra).split(",") if m.strip()]
    if not (fra and til and all(os.environ.get(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS"))):
        log.warning("Fejlbesked springes over – mangler afsender, modtager eller SMTP.")
        return False
    _send_smtp(fra, til, "DTB Vejr – opdateringen fejlede", f"<p>{tekst}</p>", tekst)
    log.info("Fejlbesked sendt til %s", ", ".join(til))
    return True


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if len(sys.argv) >= 3 and sys.argv[1] == "fejl":
        send_fejl(" ".join(sys.argv[2:]))
