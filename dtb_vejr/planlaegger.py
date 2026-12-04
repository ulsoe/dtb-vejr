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
INDHENT_EFTER = timedelta(minutes=10)        # så længe efter et tidspunkt skal kørslen være kommet
INDHENT_TIL = timedelta(minutes=90)          # senere end dette indhentes et misset tidspunkt ikke


def naeste_tidspunkt(opdateringer: list[int], nu: datetime) -> datetime:
    nu = nu.astimezone(TZ)
    for dag in range(0, 3):
        d = nu.date() + timedelta(days=dag)
        for h in sorted(opdateringer):
            t = datetime.combine(d, time(h), TZ)
            if t > nu:
                return t
    raise RuntimeError("ingen opdateringstidspunkter i config.yaml")


def forrige_tidspunkt(opdateringer: list[int], nu: datetime) -> datetime | None:
    nu = nu.astimezone(TZ)
    tider = [datetime.combine(nu.date(), time(h), TZ) for h in sorted(opdateringer)]
    tider = [t for t in tider if t <= nu]
    return tider[-1] if tider else None


def plan(opdateringer: list[int], nu: datetime, seneste: datetime | None = None) -> dict:
    """seneste = hvornår Vejroversigt sidst blev startet. Er det seneste tidspunkt sprunget over
    (fx fordi GitHub afbrød den planlægger, der ventede på det), startes kørslen med det samme."""
    forrige = forrige_tidspunkt(opdateringer, nu)
    if (seneste is not None and forrige is not None and INDHENT_EFTER <= nu - forrige <= INDHENT_TIL
            and seneste < forrige - timedelta(minutes=2)):
        return {"sov": 0, "koer": True, "naeste": forrige, "indhent": True}
    naeste = naeste_tidspunkt(opdateringer, nu)
    vent = naeste - nu.astimezone(TZ)
    if vent <= MAKS_VENT:
        return {"sov": int(vent.total_seconds()), "koer": True, "naeste": naeste}
    return {"sov": int(MAKS_VENT.total_seconds()), "koer": False, "naeste": naeste}


def main():
    cfg = yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))
    s = os.environ.get("SENESTE_KOERSEL", "").strip()
    seneste = datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    p = plan(cfg["opdateringer"], datetime.now(TZ), seneste)
    linjer = [f"sov={p['sov']}", f"koer={'true' if p['koer'] else 'false'}", f"naeste={p['naeste']:%d.%m kl. %H:%M}"]
    if p.get("indhent"):
        print("Kørslen", f"{p['naeste']:%H:%M}", "er ikke kommet – starter den nu.")
    print("Næste opdatering:", f"{p['naeste']:%d.%m kl. %H:%M}", "– venter", p["sov"] // 60, "min",
          "og starter den" if p["koer"] else "og venter så videre")
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
        f.write("\n".join(linjer) + "\n")


if __name__ == "__main__":
    main()
