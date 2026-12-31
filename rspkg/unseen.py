"""RS-Fault-U: fault types written after the RS-PKG conditions were frozen (v0.7), to probe coverage.

None of these was used to write or tune a condition. Each reuses the RS-Fault scene generator and the
clean vegetation-change plan, and changes one thing.
"""
from __future__ import annotations

from . import plans as P
from .rsfault import Task, _reproject_both, _scenes
from .synth import shift_grid, static_meta


def build_tasks(seeds=(1, 2, 3, 4, 5)) -> list[Task]:
    tasks: list[Task] = []
    for sd in seeds:
        def mk(fid, kind, plan, t1=None, t2=None, meta1=None, meta2=None, post=None):
            a, b = _scenes(sd, t1, t2)
            if post:
                a, b = post(a, b)
            srcs = {"t1": static_meta(a), "t2": static_meta(b)}
            srcs["t1"].update(meta1 or {})
            srcs["t2"].update(meta2 or {})
            tasks.append(Task(f"{fid}-s{sd}", fid, kind, plan["goal"], plan, srcs, {"t1": a, "t2": b}, {}, set()))

        va = P.veg_change_area()
        mk("U1 area in Web Mercator", "static", _reproject_both(va, "EPSG:3857"))
        mk("U2 change threshold too low", "static", P.veg_change_area(t=0.05))
        mk("U3 scaling skipped on one date", "static", P.drop_step(va, "s5", "s4"))
        mk("U4 wrong BOA offset", "static", P.edit(va, lambda p: p["steps"][4].setdefault("params", {}).update(boa_add_offset=0)))
        mk("U5 grid offset 5 m", "runtime", va, post=lambda a, b: (a, shift_grid(b, 5.0)))
        mk("U6 narrow NIR (B8A) in NDVI", "static", P.edit(va, lambda p: [
            x.update(operator="compute_nd", params={"index": "NDVI", "a": "B8A", "b": "B4"})
            for x in p["steps"] if x["operator"] == "compute_ndvi"]))
        def mask_last(p):
            mp = p["steps"][3].pop("params", None)
            p["steps"][3].update(operator="scale_reflectance", inputs=["src:t2"])
            p["steps"][4].update(operator="compute_ndvi", inputs=["s4"])
            p["steps"][5].update(operator="mask_clouds_scl", inputs=["s5"], params=mp)
        mk("U7 mask after the index", "static", P.edit(va, mask_last))
    return tasks
