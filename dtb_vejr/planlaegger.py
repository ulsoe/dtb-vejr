"""Planlægger: GitHubs egen tidsplan kan være timevis forsinket, så vi venter selv til næste tidspunkt.

Workflowet .github/workflows/planlaegger.yml kører dette modul, sover det antal sekunder, der
skrives ud, starter vejr.yml (hvis koer=true) og starter derefter sig selv igen. Et GitHub-job
må højst køre 6 timer, så lange ventetider (fx om natten) deles op i flere omgange.

    python -m dtb_vejr.planlaegger      # skriver sov=<sek>, koer=<true/false>, naeste=<tid> til GITHUB_OUTPUT
"""
from __future__ import annotations

import os
from datetime import datetime, time, timedelta

import yaml

from .analyse import TZ
from .byg import ROD

MAKS_VENT = timedelta(hours=5, minutes=40)   # under GitHubs grænse på 6 timer pr. job


def naeste_tidspunkt(opdateringer: list[int], nu: datetime) -> datetime:
    nu = nu.astimezone(TZ)
    for dag in range(0, 3):
        d = nu.date() + timedelta(days=dag)
        for h in sorted(opdateringer):
            t = datetime.combine(d, time(h), TZ)
            if t > nu + timedelta(seconds=60):
                return t
    raise RuntimeError("ingen opdateringstidspunkter i config.yaml")


def plan(opdateringer: list[int], nu: datetime) -> dict:
    naeste = naeste_tidspunkt(opdateringer, nu)
    vent = naeste - nu.astimezone(TZ)
    if vent <= MAKS_VENT:
        return {"sov": int(vent.total_seconds()), "koer": True, "naeste": naeste}
    return {"sov": int(MAKS_VENT.total_seconds()), "koer": False, "naeste": naeste}


def main():
    cfg = yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))
    p = plan(cfg["opdateringer"], datetime.now(TZ))
    linjer = [f"sov={p['sov']}", f"koer={'true' if p['koer'] else 'false'}", f"naeste={p['naeste']:%d.%m kl. %H:%M}"]
    print("Næste opdatering:", f"{p['naeste']:%d.%m kl. %H:%M}", "– venter", p["sov"] // 60, "min",
          "og starter den" if p["koer"] else "og venter så videre")
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
        f.write("\n".join(linjer) + "\n")


if __name__ == "__main__":
    main()
