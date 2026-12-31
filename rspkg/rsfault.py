"""RS-Fault: fault-injection benchmark for remote sensing agents.

A task = (goal, a plan as an upstream planner produced it, declared source metadata, the actual
rasters, a catalog of alternative acquisitions, and ground truth). Faults live either in the
plan (static faults) or in the data (runtime faults). Clean tasks measure false alarms.

Outcome per (task, config):
  correct        final output matches ground truth
  silent_error   the run finished without any error signal, but the output is wrong
  detected       an error signal was raised and the run stopped (no wrong output delivered)
  wrong_after_repair  repairs were made but the output is still wrong
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

import numpy as np

from . import plans as P
from .orchestrator import CONFIGS, Orchestrator
from .synth import make_scene, shift_grid, static_meta
from .tools import Raster, Report, reproject

LOSS = (slice(32, 48), slice(8, 24))     # vegetation-loss block on the 64x64 10 m grid
WATER = (slice(8, 16), slice(40, 56))
TRUE_AREA = 16 * 16 * 100.0
GAIN_AREA = 16 * 8 * 100.0               # vegetation-gain block, only in scenes made with veg_gain=True


@dataclass
class Task:
    id: str
    fault: str
    kind: str                 # clean | static | runtime
    goal: str
    plan: dict
    sources: dict             # declared metadata (what the agent believes)
    rasters: dict             # actual data
    catalog_meta: dict = field(default_factory=dict)
    expected: set = field(default_factory=set)
    truth_area: float = TRUE_AREA      # area goals: what the goal asks for on these scenes


def _scenes(seed, t1=None, t2=None):
    return (make_scene("2026-05-01", seed=seed, **(t1 or {})),
            make_scene("2026-08-01", veg_loss=True, seed=seed + 100, **(t2 or {})))


def _alt(date, seed, slot, **kw):
    r = make_scene(date, veg_loss=slot != "t1", seed=seed, **kw)
    m = static_meta(r)
    m["slot"] = slot
    return r, m


def _reproject_both(plan, crs):
    def f(p):
        steps = []
        for x in p["steps"]:
            steps.append(x)
            if x["id"] in ("s2", "s5"):
                steps.append(P.s("p" + x["id"], "reproject", [x["id"]], target_crs=crs))
        for x in steps:
            if not x["id"].startswith("p"):
                x["inputs"] = [{"s2": "ps2", "s5": "ps5"}.get(r, r) for r in x["inputs"]]
        p["steps"] = steps
    return P.edit(plan, f)


def build_tasks(seeds=(1, 2, 3)) -> list[Task]:
    tasks: list[Task] = []
    for sd in seeds:
        def mk(fid, kind, plan, t1=None, t2=None, meta1=None, meta2=None, catalog=(), expected=(), post=None,
               more=(), truth_area=TRUE_AREA):
            a, b = _scenes(sd, t1, t2)
            if post:
                a, b = post(a, b)
            srcs = {"t1": static_meta(a), "t2": static_meta(b)}
            srcs["t1"].update(meta1 or {})
            srcs["t2"].update(meta2 or {})
            rasters = {"t1": a, "t2": b}
            cat = {}
            for name, (r, m) in dict(catalog).items():
                rasters[name], cat[name] = r, m
            for name, r in dict(more).items():             # further acquisitions the plan already uses
                rasters[name], srcs[name] = r, static_meta(r)
            tasks.append(Task(f"{fid}-s{sd}", fid, kind, plan["goal"], plan, srcs, rasters, cat, set(expected), truth_area))

        va, burn, water = P.veg_change_area(), P.burn_scar(), P.water_map()
        # ------------------------------------------------------------ clean
        mk("C0 clean veg-area", "clean", va)
        mk("C1 clean burn", "clean", burn)
        mk("C2 clean water", "clean", water)
        mk("C3 clean water (band-bound)", "clean", P.water_nd())
        # ------------------------------------------------------------ static faults
        mk("F01 crs mismatch", "static", va,
           post=lambda a, b: (a, _as_raster_meta(reproject(b, "EPSG:32651"))), expected={"C_same_crs"})
        mk("F02 missing NIR band", "static", va, t1=dict(drop_bands=("B8",)),
           catalog={"t1b": _alt("2026-05-06", sd + 7, "t1")}, expected={"C_bands_ndvi"})
        mk("F03 mixed resolution", "static", P.burn_scar(resample=False), expected={"C_res_nbr"})
        mk("F04 no mask, cloudy", "static", P.drop_step(va, "s4", "src:t2"), t2=dict(cloud_frac=0.4),
           expected={"P_mask_before_index"})
        mk("F06 double scaling", "static", P.edit(va, lambda p: (
            p["steps"].insert(2, P.s("x", "scale_reflectance", ["s2"])), p["steps"][3]["inputs"].__setitem__(0, "x"))),
           expected={"C_not_scaled"})
        mk("F07 area in degrees", "static", _reproject_both(va, "EPSG:4326"), expected={"C_projected_crs"})
        mk("F08 NDVI for water", "static", P.water_map("compute_ndvi"), expected={"C_index_is_ndwi"})
        mk("F09 threshold out of range", "static", P.veg_change_area(t=3.0), expected={"C_t_change"})
        mk("F10 wrong index for goal", "static",
           P.edit(P.veg_change_area(), lambda p: (p.update(goal="BurnScarMap"), p["steps"].pop())),
           expected={"G_burn_index"})
        mk("F11 same date twice", "static", va, post=lambda a, b: (a, _duplicate(a)),
           catalog={"t2b": _alt("2026-08-06", sd + 11, "t2")}, expected={"C_distinct_dates"})
        mk("F12 index mismatch", "static", P.edit(va, lambda p: p["steps"][5].update(operator="compute_ndwi")),
           expected={"C_same_index"})
        # ---- faults observed in Earth-Bench model trajectories (band binding)
        mk("F13 band swap (EB-observed)", "static", P.water_nd(a="B8", b="B3"), expected={"C_nd_roles"})
        mk("F14 wrong band (EB-observed)", "static", P.water_nd(a="B3", b="B4"), expected={"C_nd_roles"})
        # ------------------------------------------------------------ runtime faults
        mk("R1 already-scaled input", "runtime", va, t1=dict(already_scaled=True),
           expected={"C_reflectance_plausible"})
        mk("R2 cloudy acquisition", "runtime", va, t2=dict(cloud_frac=0.6),
           catalog={"t2b": _alt("2026-08-06", sd + 13, "t2")}, expected={"C_masked_nodata"})
        mk("R3 grid offset 20 m", "runtime", va, post=lambda a, b: (a, shift_grid(b, 20.0)),
           expected={"C_same_grid"})
        # ------------------------------------------------ change direction and composites (scenes with loss and gain)
        vl, both, gain = P.veg_loss_area(), TRUE_AREA + GAIN_AREA, dict(veg_gain=True)
        mk("C4 clean veg-loss, scene with gain", "clean", vl, t2=gain)
        mk("C5 clean veg-change, scene with gain", "clean", va, t2=gain, truth_area=both)
        mk("F15 reversed dates", "static", P.edit(vl, lambda p: p["steps"][6]["inputs"].reverse()), t2=gain,
           expected={"C_date_order"})
        mk("F16 DN and reflectance composited", "static", P.mixed_scaling_composite(), t2=gain,
           more={"t2b": make_scene("2026-08-06", veg_loss=True, veg_gain=True, seed=sd + 31)}, expected={"C_same_scaled"})
        mk("F17 two-sided threshold for loss", "static", P.edit(vl, lambda p: p["steps"][7].update(operator="threshold_change")),
           t2=gain, expected={"G_dir_loss"})
        mk("F18 one-sided threshold for change", "static", P.edit(va, lambda p: p["steps"][7].update(operator="threshold_loss")),
           t2=gain, truth_area=both, expected={"G_dir_both"})
        # ------------------------------------------------ water level (the pond is larger on the later date)
        rise = dict(lake_rise=True)
        masks = lambda **kw: P.edit(vl, lambda p: [x.update(params=dict(kw)) for x in p["steps"] if x["operator"] == "mask_clouds_scl"])
        mk("C6 clean veg-loss, lake rises", "clean", vl, t2=rise)
        mk("F19 water not masked, lake rises", "static", masks(), t2=rise, expected={"G_water_masked"})
        mk("F20 shore not masked, lake rises", "static", masks(classes=P.VEG_MASK), t2=rise, expected={"G_shore_buffer"})
    return tasks


def _as_raster_meta(r: Raster) -> Raster:
    return r


def _duplicate(r: Raster) -> Raster:
    """The same acquisition delivered twice (e.g. a catalog query that returned one scene)."""
    return copy.deepcopy(r)


# ---------------------------------------------------------------- scoring
def truth_ok(goal: str, output, true_area: float = TRUE_AREA) -> tuple[bool, float | None]:
    if output is None:
        return False, None
    if isinstance(output, Report):
        area = output.values.get("changed_area_m2", 0.0)
        err = (area - true_area) / true_area
        return abs(err) <= 0.05, err
    band = output.bands.get("MASK")
    if band is None or band.shape != (64, 64):
        return False, None
    pred = band == 1
    truth = np.zeros((64, 64), bool)
    truth[WATER if goal == "WaterMap" else LOSS] = True
    iou = (pred & truth).sum() / max(1, (pred | truth).sum())
    return iou >= 0.8, float(iou)


def classify(trace, ok: bool) -> str:
    if trace.status == "success":
        if ok:
            return "correct"
        return "wrong_after_repair" if trace.repaired else "silent_error"
    return "detected"


def run(tasks: list[Task], configs=("no_verify", "static_only", "runtime_only", "detect_both", "full"),
        kg=None, policy_dir=None) -> list[dict]:
    orch = Orchestrator(kg, policy_dir)
    rows = []
    for t in tasks:
        for c in configs:
            tr = orch.run(copy.deepcopy(t.plan), copy.deepcopy(t.sources), t.rasters, copy.deepcopy(t.catalog_meta),
                          CONFIGS[c])
            ok, score = truth_ok(t.plan["goal"] if tr.plan is None else tr.plan["goal"], tr.output, t.truth_area)
            seen = {v["condition"] for v in tr.static_violations + tr.runtime_violations + tr.warnings}
            rows.append({
                "task": t.id, "fault": t.fault, "kind": t.kind, "config": c, "status": tr.status,
                "outcome": classify(tr, ok), "score": score,
                "expected_detected": bool(t.expected & seen) if t.expected else None,
                "false_alarm": (t.kind == "clean" and tr.detected),
                "edits": len(tr.edits), "static_rounds": tr.static_rounds, "runtime_rounds": tr.runtime_rounds,
                "executions": tr.executions, "seconds": round(tr.seconds, 3),
                "conditions": sorted(seen), "exception": tr.exception,
            })
    return rows


def summarize(rows: list[dict]) -> dict:
    out = {}
    for c in sorted({r["config"] for r in rows}, key=lambda x: list(CONFIGS).index(x)):
        rs = [r for r in rows if r["config"] == c]
        faulty = [r for r in rs if r["kind"] != "clean"]
        clean = [r for r in rs if r["kind"] == "clean"]
        n = len(faulty)
        cnt = lambda o, rr=faulty: sum(r["outcome"] == o for r in rr)
        out[c] = {
            "faulty_tasks": n,
            "correct": cnt("correct") / n,
            "silent_error": cnt("silent_error") / n,
            "detected": cnt("detected") / n,
            "wrong_after_repair": cnt("wrong_after_repair") / n,
            "clean_correct": sum(r["outcome"] == "correct" for r in clean) / max(1, len(clean)),
            "false_alarm": sum(r["false_alarm"] for r in clean) / max(1, len(clean)),
            "mean_edits": float(np.mean([r["edits"] for r in faulty])),
            "mean_executions": float(np.mean([r["executions"] for r in faulty])),
        }
    return out
