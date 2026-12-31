"""Choose the held-out real windows D-G by the rules in reports/real_holdout/protocol.md. Looks at SCL and, for fires, the burn share only.

    python scripts/pick_holdout.py --cache .cache/s2real
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rspkg import realdata as RD  # noqa: E402

BAD = [0, 1, 3, 8, 9, 10, 11]
SITES = {
    "D": dict(lon=127.83, lat=35.25, tiles=["52SCE"], t1="2025-03-01/2025-03-20", t2="2025-04-01/2025-05-31", by="burn", share=.4),
    "E": dict(lon=126.50, lat=36.55, tiles=["52SCF", "52SBF"], t1="2023-03-01/2023-04-01", t2="2023-04-08/2023-05-31", by="burn", share=.4),
    "F": dict(lon=127.90, lat=37.97, tiles=["52SCH"], t1="2024-05-15/2024-06-30", t2="2024-09-15/2024-11-10", by="water", share=.2),
    "G": dict(lon=126.85, lat=35.80, tiles=["52SCE"], t1="2024-05-15/2024-06-30", t2="2024-09-15/2024-11-10", by="fixed"),
}


def search(tile, period):
    a, b = period.split("/")
    q = {"collections": ["sentinel-2-l2a"], "query": {"grid:code": {"eq": f"MGRS-{tile}"}},
         "datetime": f"{a}T00:00:00Z/{b}T23:59:59Z", "limit": 200}
    req = urllib.request.Request(RD.STAC, json.dumps(q).encode(), {"content-type": "application/json"})
    f = json.load(urllib.request.urlopen(req, timeout=60))["features"]
    return [x for x in f if x["properties"].get("earthsearch:boa_offset_applied")]


def band(href, item, b, x0, y1, size):
    """Window of one band; pixels outside the tile are 0."""
    import rasterio
    from rasterio.windows import from_bounds
    with rasterio.open(RD.FS.register(f"pick/{item}/{b}.tif", href), opener=RD.FS) as s:
        w = from_bounds(x0, y1 - size, x0 + size, y1, s.transform).round_offsets().round_lengths()
        return s.read(1, window=w, boundless=True, fill_value=0)


def bad_share(a):
    f, x, y = a
    z = band(f["assets"]["scl"]["href"], f["id"], "scl", x, y, 3200)
    return f["id"], f["properties"]["datetime"][:10], float(np.isin(z, BAD).mean()), float((z == 0).mean()), float((z == 6).mean())


def centre(d):
    from rasterio.warp import transform
    (cx,), (cy,) = transform("EPSG:4326", "EPSG:32652", [d["lon"]], [d["lat"]])
    return cx, cy


def clearest(d, scenes):
    """Lowest tile cloud cover among the scenes that fully cover the window at the site centre (amendment 1)."""
    cx, cy = centre(d)
    x, y = int(round((cx - 1600) / 20) * 20), int(round((cy + 1600) / 20) * 20)
    for f in sorted(scenes, key=lambda f: (f["properties"]["eo:cloud_cover"], f["id"])):
        if (band(f["assets"]["scl"]["href"], f["id"], "scl", x, y, 3200) != 0).all():
            return f
    return None


def place(d, tile, s1, s2):
    cx, cy = centre(d)
    if d["by"] == "fixed":
        return int(round((cx - 1600) / 20) * 20), int(round((cy + 1600) / 20) * 20), None
    x0, y1, size = int(round((cx - 9600) / 20) * 20), int(round((cy + 9600) / 20) * 20), 19200
    get = lambda f, k: band(f["assets"][k]["href"], f["id"], k, x0, y1, size).astype(np.float32)  # noqa: E731
    z1 = get(s1, "scl")
    ok = ~np.isin(z1, BAD)
    if d["by"] == "water":
        hit = z1 == 6
    else:
        z2 = get(s2, "scl")
        ok &= ~np.isin(z2, BAD)

        def nbr(f):       # COG values have the offset applied: reflectance = DN / 10000
            n, s = get(f, "nir08"), get(f, "swir22")
            return (n - s) / np.maximum(n + s, 1)
        hit = (nbr(s1) - nbr(s2) > .27) & (z1 != 6) & (z2 != 6) & ok
    best = []
    for j in range(0, size // 20 - 159, 80):
        for i in range(0, size // 20 - 159, 80):
            o, h = ok[j:j + 160, i:i + 160].mean(), hit[j:j + 160, i:i + 160].mean()
            if o >= .95:
                best.append((abs(h - d["share"]), x0 + i * 20, y1 - j * 20, float(h)))
    return min(best)[1:] if best else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=".cache/s2real")
    ap.add_argument("--out", default="reports/real_holdout/windows.json")
    ap.add_argument("--sites", nargs="*", default=list(SITES))
    a = ap.parse_args()
    res = {}
    with ProcessPoolExecutor(8) as ex:
        for n, d in ((n, SITES[n]) for n in a.sites):
            for tile in d["tiles"]:
                f1, f2 = search(tile, d["t1"]), search(tile, d["t2"])
                p1, p2 = clearest(d, f1), clearest(d, f2)
                if not p1 or not p2:
                    res[n] = {"dropped": f"{tile}: no scene with a true offset flag covers the site"}
                    continue
                w = place(d, tile, p1, p2)
                if w is None:
                    res[n] = {"dropped": f"{tile}: no candidate window"}
                    continue
                x, y, share = w
                sel = {}
                for k, fs in (("t1", f1), ("t2", f2)):
                    seen, keep = set(), []
                    for r in sorted((r for r in ex.map(bad_share, [(f, x, y) for f in fs]) if r[3] == 0), key=lambda r: (r[2], r[0])):
                        if r[1] not in seen:
                            seen.add(r[1])
                            keep.append(r)
                    sel[k] = keep
                s, t = sel["t1"], sel["t2"]
                if len(s) < 2 or len(t) < 4:
                    res[n] = {"dropped": f"{tile}: too few scenes ({len(s)}, {len(t)})"}
                    continue
                rest = t[2:]
                m = min(rest, key=lambda r: abs(r[2] - .4))
                c = min((r for r in rest if r is not m), key=lambda r: abs(r[2] - .7))
                roles = dict(t1=s[0], t1b=s[1], t2=t[0], t2b=t[1], t2m=m, t2c=c)
                res[n] = {"x0": x, "y1": y, "tile": tile, "placement_share": share, "water_share_t1": s[0][4], "water": s[0][4] >= .05,
                          "ids": {k: r[0] for k, r in roles.items()}, "bad_share": {k: round(r[2], 3) for k, r in roles.items()}}
                break
            print(n, json.dumps(res[n]), flush=True)
        jobs = [(i, r["x0"], r["y1"], 3200, Path(a.cache)) for r in res.values() if "ids" in r for i in r["ids"].values()]
        list(ex.map(RD.load_scene, *zip(*jobs)))
    (ROOT / a.out).write_text(json.dumps(res, indent=1))
    print("downloaded", len(jobs))


if __name__ == "__main__":
    main()
