"""Held-out windows outside Korea (H-K), by reports/real_global/protocol.md.

  python scripts/run_global.py pick --cache .cache/s2real     choose windows and scenes, download them
  python scripts/run_global.py run  --cache .cache/s2real     expert plans, five configurations

Uses pick_holdout.py and rspkg/realdata.py unchanged; only the site list, the UTM zone and the zone of F01 are set here.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import pick_holdout as PH  # noqa: E402
from rspkg import RSPKG, Compiler, orchestrator as O, realdata as RD  # noqa: E402

OUT = ROOT / "reports" / "real_global"
SITES = {
    "H": dict(lon=-118.57, lat=34.08, epsg=32611, tiles=["11SLT"], t1="2024-12-01/2025-01-06", t2="2025-01-12/2025-03-31", by="burn", share=.4),
    "I": dict(lon=26.10, lat=41.05, epsg=32635, tiles=["35TMF"], t1="2023-07-01/2023-08-18", t2="2023-09-05/2023-10-31", by="burn", share=.4),
    "J": dict(lon=146.00, lat=-37.20, epsg=32755, tiles=["55HDU"], t1="2023-11-15/2024-01-15", t2="2024-03-15/2024-05-31", by="water", share=.2),
    "K": dict(lon=-60.60, lat=-33.90, epsg=32720, tiles=["20HQH"], t1="2024-01-15/2024-02-29", t2="2024-04-15/2024-06-15", by="fixed"),
}
MIN_CLOUDY = .4


def centre(d):
    from rasterio.warp import transform
    (cx,), (cy,) = transform("EPSG:4326", f"EPSG:{d['epsg']}", [d["lon"]], [d["lat"]])
    return cx, cy


def pick(a):
    PH.SITES, PH.centre = SITES, centre
    sys.argv = ["pick", "--cache", a.cache, "--out", "reports/real_global/windows.json"]
    PH.main()


REPROJECT = RD.reproject


def build(aoi, w, cache):
    """All tasks of one window; F01 goes to the UTM zone west of the window's own."""
    west = f"EPSG:{SITES[aoi]['epsg'] - 1}"
    RD.reproject = lambda r, crs, *x, **k: REPROJECT(r, west if crs == "EPSG:32651" else crs, *x, **k)
    load = lambda i, **k: RD.load_scene(i, w["x0"], w["y1"], 3200, Path(cache), **k)  # noqa: E731
    sc = {k: load(i) for k, i in w["ids"].items()}
    raw = [load(w["ids"][k], native_dn=False) for k in ("t1", "t2")]
    tasks = RD.build_tasks(aoi, sc, water=w["water"], extra={"X1 COG values taken as native DN": tuple(raw)})
    if w["bad_share"]["t2c"] < MIN_CLOUDY:
        tasks = [t for t in tasks if "R2" not in t.fault]
    return tasks


def window(job):
    aoi, w, cache = job
    tasks = build(aoi, w, cache)
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
    traces, run = [], O.Orchestrator.run

    def recorded(self, *x, **k):
        traces.append(run(self, *x, **k))
        return traces[-1]
    O.Orchestrator.run = recorded
    rows = []
    with tempfile.TemporaryDirectory() as p:
        Compiler(kg).write(p)
        for t in tasks:
            for c in ("no_verify", "static_only", "runtime_only", "detect_both", "full"):
                r = RD.run([t], kg, p, configs=(c,))[0]
                tr = traces[-1]
                r["final_warnings"] = sorted({v["condition"] for v in tr.final_warnings})
                r["edit_log"] = [str(e)[:200] for e in tr.edits]
                r["area_m2"] = tr.output.values.get("changed_area_m2") if isinstance(tr.output, RD.Report) else None
                rows.append(r)
    return rows


def run(a):
    wins = json.loads((OUT / "windows.json").read_text())
    jobs = [(k, w, a.cache) for k, w in wins.items() if "ids" in w and k in a.aois]
    with ProcessPoolExecutor(2) as ex:
        rows = [r for part in ex.map(window, jobs) for r in part]
    (OUT / "expert_rows.json").write_text(json.dumps(rows, indent=1, default=str))
    report(rows)


def label(r):
    if r["outcome"] in ("silent_error", "wrong_after_repair"):
        return "wrong, warning" if r["final_warnings"] else "wrong, no signal"
    return {"detected": "stopped"}.get(r["outcome"], r["outcome"])


def report(rows):
    small = lambda r: r["ref_area_m2"] is not None and r["ref_area_m2"] < 1e4  # noqa: E731
    for name, sel in (("headline (reference >= 1 ha)", lambda r: not small(r)), ("small reference", small)):
        print("##", name)
        for w in sorted({r["task"][0] for r in rows}) + ["all"]:
            for kind in ("clean", "faulty"):
                for c in ("no_verify", "static_only", "runtime_only", "detect_both", "full"):
                    n = Counter(label(r) for r in rows if sel(r) and r["config"] == c and (r["kind"] == "clean") == (kind == "clean")
                                and w in ("all", r["task"][0]))
                    if n and (w == "all" or c in ("no_verify", "full")):
                        print(w, kind, c, sum(n.values()), dict(n))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("pick", "run"))
    ap.add_argument("--cache", default=".cache/s2real")
    ap.add_argument("--aois", nargs="*", default=list(SITES))
    a = ap.parse_args()
    {"pick": pick, "run": run}[a.step](a)
