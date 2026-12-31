"""RS-Fault-C: compound faults (two or three RS-Fault faults injected into one vegetation-change task).

Each fault is a component that can edit the plan (by step id), change the scenes' generation
arguments, transform the generated scenes, add catalog acquisitions and name the condition(s) that
should fire. Components that touch the same thing in conflicting ways are never combined.

The out-of-range threshold (F09) is left out: it encodes user intent and escalates by design.
"""
from __future__ import annotations

import copy
import itertools
import random
from dataclasses import dataclass, field

from . import plans as P
from .rsfault import Task, _alt, _duplicate, _reproject_both
from .synth import make_scene, shift_grid, static_meta
from .tools import reproject


@dataclass
class Fault:
    key: str
    name: str
    kind: str                                   # static | runtime
    plan: callable = None                       # plan -> plan
    t1: dict = field(default_factory=dict)      # make_scene kwargs for May
    t2: dict = field(default_factory=dict)      # make_scene kwargs for August
    post: callable = None                       # (a, b) -> (a, b)
    catalog: callable = None                    # seed -> {name: (raster, meta)}
    expected: frozenset = frozenset()
    touches: frozenset = frozenset()            # resources that may not be shared with another fault


def _insert_double_scaling(p):
    i = next(k for k, x in enumerate(p["steps"]) if x["id"] == "s2")
    p["steps"].insert(i + 1, P.s("x", "scale_reflectance", ["s2"]))
    for x in p["steps"]:
        if x["id"] == "s3":
            x["inputs"] = ["x" if r in ("s2", "ps2") else r for r in x["inputs"]]


def _set(step_id, **kv):
    def f(p):
        for x in p["steps"]:
            if x["id"] == step_id:
                x.update({k: v for k, v in kv.items() if k != "params"})
                if "params" in kv:
                    x.setdefault("params", {}).update(kv["params"])
    return f


FAULTS = [
    Fault("CRS", "CRS mismatch", "static", post=lambda a, b: (a, reproject(b, "EPSG:32651")),
          expected=frozenset({"C_same_crs"}), touches=frozenset({"b_geometry"})),
    Fault("NIR", "missing NIR band", "static", t1=dict(drop_bands=("B8",)),
          catalog=lambda sd: {"t1b": _alt("2026-05-06", sd + 7, "t1")},
          expected=frozenset({"C_bands_ndvi"}), touches=frozenset({"t1_bands"})),
    Fault("MASK", "no cloud mask, cloudy", "static", plan=lambda p: P.drop_step(p, "s4", "src:t2"),
          t2=dict(cloud_frac=0.4), expected=frozenset({"P_mask_before_index"}),
          touches=frozenset({"t2_cloud", "s4"})),
    Fault("DSCALE", "double scaling", "static", plan=lambda p: P.edit(p, _insert_double_scaling),
          expected=frozenset({"C_not_scaled"}), touches=frozenset({"t1_scaling"})),
    Fault("DEG", "area in degrees", "static", plan=lambda p: _reproject_both(p, "EPSG:4326"),
          expected=frozenset({"C_projected_crs"}), touches=frozenset({"crs_all"})),
    Fault("DATE", "same date twice", "static", post=lambda a, b: (a, _duplicate(a)),
          catalog=lambda sd: {"t2d": _alt("2026-08-06", sd + 11, "t2")},
          expected=frozenset({"C_distinct_dates"}), touches=frozenset({"b_geometry", "t2_cloud", "b_content"})),
    Fault("IDX", "index mismatch", "static", plan=lambda p: P.edit(p, _set("s6", operator="compute_ndwi")),
          expected=frozenset({"C_same_index"}), touches=frozenset({"s6"})),
    Fault("SCALED", "input already scaled", "runtime", t1=dict(already_scaled=True),
          expected=frozenset({"C_reflectance_plausible", "C_reflectance_nonneg"}), touches=frozenset({"t1_scaling"})),
    Fault("CLOUD", "cloudy acquisition", "runtime", t2=dict(cloud_frac=0.6),
          catalog=lambda sd: {"t2c": _alt("2026-08-06", sd + 13, "t2")},
          expected=frozenset({"C_masked_nodata"}), touches=frozenset({"t2_cloud"})),
    Fault("GRID", "grid offset 20 m", "runtime", post=lambda a, b: (a, shift_grid(b, 20.0)),
          expected=frozenset({"C_same_grid"}), touches=frozenset({"b_geometry"})),
]
BY_KEY = {f.key: f for f in FAULTS}


def compatible(keys) -> bool:
    seen = set()
    for k in keys:
        t = BY_KEY[k].touches
        if seen & t:
            return False
        seen |= t
    return True


def make_task(keys, seed, base=None, scene=None) -> Task:
    """base: the plan the faults go into (default: the expert plan); scene: edit of the August scene before the faults."""
    fs = [BY_KEY[k] for k in keys]
    plan = base or P.veg_change_area()
    kw1, kw2 = {}, {}
    for f in fs:
        if f.plan:
            plan = f.plan(plan)
        kw1.update(f.t1)
        kw2.update(f.t2)
    a = make_scene("2026-05-01", seed=seed, **kw1)
    b = make_scene("2026-08-01", veg_loss=True, seed=seed + 100, **kw2)
    b = scene(b) if scene else b
    for f in fs:
        if f.post:
            a, b = f.post(a, b)
    srcs = {"t1": static_meta(a), "t2": static_meta(b)}
    rasters, cat = {"t1": a, "t2": b}, {}
    for f in fs:
        if f.catalog:
            for name, (r, m) in f.catalog(seed).items():
                rasters[name], cat[name] = r, m
    expected = set().union(*(f.expected for f in fs))
    t = Task(f"{'+'.join(keys)}-s{seed}", "+".join(keys), "compound", plan["goal"], plan, srcs, rasters, cat, expected)
    t.keys = tuple(keys)
    return t


def combos(k: int, n_max: int | None = None, rng_seed: int = 0):
    all_c = [c for c in itertools.combinations([f.key for f in FAULTS], k) if compatible(c)]
    if n_max is not None and len(all_c) > n_max:
        all_c = sorted(random.Random(rng_seed).sample(all_c, n_max))
    return all_c


def build(k_values=(1, 2, 3), seeds=(1, 2, 3), n_max_per_k=None):
    tasks = []
    for k in k_values:
        for c in combos(k, (n_max_per_k or {}).get(k)):
            for sd in seeds:
                tasks.append(make_task(c, sd))
    return tasks
