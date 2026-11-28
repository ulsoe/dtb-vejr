"""Beregner køretider fra basen (config.yaml: base) til alle målepunkter.

Køres kun igen, hvis basen eller målepunkterne ændres:
    python tools/koretider.py

Bruger den offentlige OSRM-server (OpenStreetMap-vejnet). Resultatet gemmes i assets/koretider.json.
"""
import json
from pathlib import Path

import requests
import yaml

ROD = Path(__file__).resolve().parent.parent


def main():
    cfg = yaml.safe_load((ROD / "config.yaml").read_text(encoding="utf-8"))
    base = cfg["base"]
    ids, pts = [], [(base["lon"], base["lat"])]
    for r in cfg["regioner"]:
        for i, p in enumerate(r["punkter"]):
            ids.append(f"{r['id']}/{i}")
            pts.append((p["lon"], p["lat"]))
    url = "https://router.project-osrm.org/table/v1/driving/" + ";".join(f"{a},{b}" for a, b in pts)
    d = requests.get(url, params={"sources": "0", "annotations": "duration,distance"},
                     headers={"User-Agent": "dtb-vejr/1.0"}, timeout=60).json()
    assert d["code"] == "Ok", d
    ud = {
        "base": base["navn"],
        "kilde": "OSRM / OpenStreetMap",
        "minutter": {i: round(t / 60) for i, t in zip(ids, d["durations"][0][1:])},
        "km": {i: round(k / 1000) for i, k in zip(ids, d["distances"][0][1:])},
    }
    (ROD / "assets" / "koretider.json").write_text(json.dumps(ud, ensure_ascii=False, indent=1), encoding="utf-8")
    print(ud["minutter"])


if __name__ == "__main__":
    main()
