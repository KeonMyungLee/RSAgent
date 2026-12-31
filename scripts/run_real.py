"""RS-Fault-Real: RS-Fault fault types on real Sentinel-2 L2A windows (Earth Search COGs).

    python scripts/run_real.py --cache .cache/s2real --out reports/real

Three 3.2 km windows in UTM 52N:
  A  Daecheong Lake shore (forest/farm, ~11 % water), June vs late July 2025 (~17 % of pixels change)
  B  edge of the March 2025 Uiseong wildfire (no water), before vs after (~37 % of pixels change)
  C  Chungju Lake (~20 % water), May vs September 2025. Held out: added after the water-mask rules, chosen by a rule fixed
     before any loss was computed (window with water share closest to 20 % on a 1.6 km grid over the lake; clearest scene per
     season, second clearest as alternative, autumn scenes closest to 40 % and 70 % cloud as t2m and t2c)
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rspkg import realdata as RD  # noqa: E402
from rspkg import RSPKG, Compiler  # noqa: E402

AOIS = {
    "A": dict(x0=365600, y1=4044200, water=True, ids=dict(
        t1="S2B_52SCF_20250605_0_L2A", t1b="S2B_52SCF_20250615_0_L2A", t2="S2B_52SCF_20250725_0_L2A",
        t2b="S2C_52SCF_20250710_0_L2A", t2m="S2A_52SCF_20250801_1_L2A", t2c="S2B_52SCF_20250705_0_L2A")),
    "B": dict(x0=461600, y1=4033600, water=False, ids=dict(
        t1="S2C_52SDF_20250322_0_L2A", t1b="S2B_52SDF_20250314_0_L2A", t2="S2C_52SDF_20250411_0_L2A",
        t2b="S2B_52SDF_20250426_0_L2A", t2m="S2C_52SDF_20250418_0_L2A", t2c="S2A_52SDF_20250403_0_L2A")),
    "C": dict(x0=429000, y1=4092000, water=True, ids=dict(
        t1="S2A_52SDF_20250530_0_L2A", t1b="S2C_52SDF_20250528_0_L2A", t2="S2A_52SDF_20250927_0_L2A",
        t2b="S2B_52SDF_20250923_0_L2A", t2m="S2C_52SDF_20250915_0_L2A", t2c="S2A_52SDF_20251109_1_L2A")),
}
# Held-out windows, chosen by scripts/pick_holdout.py under reports/real_holdout/protocol.md
_W = Path(__file__).resolve().parents[1] / "reports" / "real_holdout" / "windows.json"
if _W.exists():
    AOIS.update({k: {f: v[f] for f in ("x0", "y1", "water", "ids")} for k, v in json.loads(_W.read_text()).items() if "ids" in v})
B_PRE_NOT_APPLIED = "S2C_52SDF_20250309_0_L2A"   # same tile and baseline, but boa_offset_applied: false


def build(cache: Path):
    tasks = []
    for a, d in AOIS.items():
        sc = {k: RD.load_scene(i, d["x0"], d["y1"], 3200, cache) for k, i in d["ids"].items()}
        raw = {k: RD.load_scene(d["ids"][k], d["x0"], d["y1"], 3200, cache, native_dn=False) for k in ("t1", "t2")}
        extra = {"X1 COG values taken as native DN": (raw["t1"], raw["t2"])}
        if a == "B":
            # 2025-03-09: the item says boa_offset_applied: false, but its DNs sit at the offset-applied level
            # (red median 631 vs 674 and 709 on flagged items of 03-22 and 03-14), so the flag is wrong.
            pre_raw = RD.load_scene(B_PRE_NOT_APPLIED, d["x0"], d["y1"], 3200, cache, native_dn=False)
            pre_fix = RD.shift_dn(pre_raw, 1000.0)
            extra["X2 offset flag wrong on one date"] = (pre_raw, raw["t2"], {"t1": pre_fix, "t2": sc["t2"]})
        tasks += RD.build_tasks(a, sc, water=d["water"], extra=extra)
    return tasks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=".cache/s2real")
    ap.add_argument("--out", default="reports/real")
    ap.add_argument("--aois", nargs="*", default=["A", "B", "C"])
    args = ap.parse_args()
    for a in set(AOIS) - set(args.aois):
        del AOIS[a]
    root = Path(__file__).resolve().parents[1]
    kg = RSPKG.load(root / "kg" / "sentinel2_optical.yaml", check_tools=True)
    with tempfile.TemporaryDirectory() as pol:      # parallel runs must not rewrite policies/
        Compiler(kg).write(pol)
        rows = RD.run(build(Path(args.cache)), kg, pol)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "rows.json").write_text(json.dumps(rows, indent=1, default=str))
    for c in sorted({r["config"] for r in rows}):
        print(c, Counter(r["outcome"] for r in rows if r["config"] == c and r["kind"] not in ("clean",)))


if __name__ == "__main__":
    main()
