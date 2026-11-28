"""Bygger det forenklede Danmarkskort (uden Bornholm) til siden.

Køres kun én gang, eller hvis regionsinddelingen ændres:
    pip install shapely
    python tools/lav_kort.py <sti til municipalities.geojson>

Kilde: kommunegrænser (GeoJSON) fra github.com/magnuslarsen/geoJSON-Danish-municipalities.
Resultat: assets/danmark_regioner.json med én SVG-sti pr. landsdel.
"""
import json
import math
import sys
from pathlib import Path

from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.ops import unary_union

# Kommunekode -> landsdel-id (matcher config.yaml)
KOMMUNER = {
    "nordjylland": [773, 787, 810, 813, 820, 825, 840, 846, 849, 851, 860],
    "vestjylland": [657, 661, 665, 671, 756, 760, 779, 791],
    "oestjylland": [615, 706, 707, 710, 727, 730, 740, 741, 746, 751, 766],
    "sydjylland": [510, 530, 540, 550, 561, 563, 573, 575, 580, 607, 621, 630],
    "fyn": [410, 420, 430, 440, 450, 461, 479, 480, 482, 492],
    "vestsjaelland": [265, 306, 316, 326, 329, 330, 340, 350],
    "hovedstaden": [101, 147, 151, 153, 155, 157, 159, 161, 163, 165, 167, 169, 173,
                    175, 183, 185, 187, 190, 201, 210, 217, 219, 223, 230, 240, 250,
                    253, 260, 269, 270],
    "sydsjaelland": [259, 320, 336, 360, 370, 376, 390],
}
UDELADT = {400, 411}  # Bornholm, Christiansø

LON0, LAT0 = 8.0, 57.8
KX = math.cos(math.radians(56.0))
SKALA = 100.0       # SVG-enheder pr. breddegrad
TOLERANCE = 0.9     # SVG-enheder (~1 km) til forenkling
MIN_AREAL = 4.0     # mindste ø i SVG-enheder² (~0,4 km²... småøer udelades)


def proj(x, y):
    return ((x - LON0) * KX * SKALA, (LAT0 - y) * SKALA)


def projicer(geom):
    def ring(r):
        return [proj(p[0], p[1]) for p in r.coords]
    if isinstance(geom, Polygon):
        return Polygon(ring(geom.exterior), [ring(i) for i in geom.interiors])
    return MultiPolygon([projicer(g) for g in geom.geoms])


def til_sti(geom):
    dele = [geom] if isinstance(geom, Polygon) else list(geom.geoms)
    ud = []
    for p in dele:
        if p.area < MIN_AREAL:
            continue
        for r in [p.exterior]:  # huller (søer/fjorde) ignoreres
            pts = list(r.coords)[:-1]
            if len(pts) >= 3:
                ud.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + "Z")
    return "".join(ud)


def main(kilde):
    data = json.loads(Path(kilde).read_text(encoding="utf-8", errors="replace"))
    kode_til_region = {k: r for r, koder in KOMMUNER.items() for k in koder}
    flader = {r: [] for r in KOMMUNER}
    ukendte = set()
    for f in data["features"]:
        kode = int(f["properties"]["lau_1"])
        if kode in UDELADT:
            continue
        region = kode_til_region.get(kode)
        if region is None:
            ukendte.add(kode)
            continue
        g = shape(f["geometry"])
        g = g if g.is_valid else g.buffer(0)
        flader[region].append(projicer(g).buffer(0.15))  # lukker små sprækker
    if ukendte:
        print("Kommunekoder uden landsdel:", sorted(ukendte))
    stier, centre = {}, {}
    for r, fl in flader.items():
        samlet = unary_union(fl).buffer(-0.15).simplify(TOLERANCE, preserve_topology=True)
        stier[r] = til_sti(samlet)
        storst = max([samlet] if isinstance(samlet, Polygon) else samlet.geoms, key=lambda p: p.area)
        c = storst.representative_point()
        centre[r] = [round(c.x, 1), round(c.y, 1)]
    print("Tegn i alt:", sum(len(s) for s in stier.values()))
    ud = {
        "viewBox": "0 0 {:.0f} {:.0f}".format((12.75 - LON0) * KX * SKALA, (LAT0 - 54.5) * SKALA),
        "regioner": stier,
        "centre": centre,
        "kilde": "Kommunegrænser: github.com/magnuslarsen/geoJSON-Danish-municipalities",
    }
    mål = Path(__file__).resolve().parent.parent / "assets" / "danmark_regioner.json"
    mål.write_text(json.dumps(ud, ensure_ascii=False), encoding="utf-8")
    print("Gemt:", mål, mål.stat().st_size, "bytes")


if __name__ == "__main__":
    main(sys.argv[1])
