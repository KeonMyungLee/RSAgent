"""Reference plans (clean) and fault-injected variants used by tests and the demo."""
from __future__ import annotations

import copy


def s(id, op, inputs, **params):
    d = {"id": id, "operator": op, "inputs": inputs}
    if params:
        d["params"] = params
    return d


REQUEST = {"t1": "2026-05-01", "t2": "2026-08-01"}     # the dates the user asked about


# clouds etc. plus water (SCL 6): a resampled shoreline otherwise looks like vegetation change
VEG_MASK = [0, 1, 3, 6, 8, 9, 10]
SHORE_BUFFER_M = 20      # one SCL pixel
VEG_PARAMS = {"classes": VEG_MASK, "water_buffer": SHORE_BUFFER_M}


def veg_change_area(t=0.2):
    return {"goal": "VegetationChangeArea", "request": dict(REQUEST), "steps": [
        s("s1", "mask_clouds_scl", ["src:t1"], classes=VEG_MASK, water_buffer=SHORE_BUFFER_M), s("s2", "scale_reflectance", ["s1"]), s("s3", "compute_ndvi", ["s2"]),
        s("s4", "mask_clouds_scl", ["src:t2"], classes=VEG_MASK, water_buffer=SHORE_BUFFER_M), s("s5", "scale_reflectance", ["s4"]), s("s6", "compute_ndvi", ["s5"]),
        s("s7", "raster_difference", ["s3", "s6"]), s("s8", "threshold_change", ["s7"], t=t),
        s("s9", "zonal_change_area", ["s8"])]}


def to_loss(plan):
    """The same workflow for the question "how much vegetation was lost": one-sided threshold, loss goal."""
    def f(p):
        p["goal"] = "VegetationLossArea"
        for x in p["steps"]:
            if x["operator"] == "threshold_change":
                x["operator"] = "threshold_loss"
    return edit(plan, f)


def veg_loss_area(t=0.2):
    return to_loss(veg_change_area(t))


def mixed_scaling_composite():
    """Loss area with the later date composited from scaled reflectance (t2) and raw DN (t2b)."""
    def f(p):
        i = next(k for k, x in enumerate(p["steps"]) if x["id"] == "s6")
        p["steps"][i:i] = [s("m2", "mask_clouds_scl", ["src:t2b"], classes=VEG_MASK, water_buffer=SHORE_BUFFER_M),
                           s("c1", "temporal_median_composite", ["s5", "m2"])]
        p["steps"][i + 2]["inputs"] = ["c1"]
    return edit(veg_loss_area(), f)


def burn_scar(resample=True):
    """Burn scar = NBR drop larger than t, water and shore masked."""
    pre = [s("r1", "resample_to_10m", ["s2"])] if resample else []
    pre2 = [s("r2", "resample_to_10m", ["s5"])] if resample else []
    a, b = ("r1", "r2") if resample else ("s2", "s5")
    return {"goal": "BurnScarMap", "request": dict(REQUEST), "steps": [
        s("s1", "mask_clouds_scl", ["src:t1"], **VEG_PARAMS), s("s2", "scale_reflectance", ["s1"]), *pre, s("s3", "compute_nbr", [a]),
        s("s4", "mask_clouds_scl", ["src:t2"], **VEG_PARAMS), s("s5", "scale_reflectance", ["s4"]), *pre2, s("s6", "compute_nbr", [b]),
        s("s7", "raster_difference", ["s3", "s6"]), s("s8", "threshold_loss", ["s7"], t=0.2)]}


def water_map(index="compute_ndwi"):
    return {"goal": "WaterMap", "steps": [
        s("s1", "mask_clouds_scl", ["src:t1"]), s("s2", "scale_reflectance", ["s1"]),
        s("s3", index, ["s2"]), s("s4", "threshold_water", ["s3"], t=0.0)]}


def composite_veg_change():
    return {"goal": "VegetationChangeMap", "steps": [
        s("s1", "mask_clouds_scl", ["src:t1"], **VEG_PARAMS), s("s2", "scale_reflectance", ["s1"]), s("s3", "compute_ndvi", ["s2"]),
        s("a1", "mask_clouds_scl", ["src:t2a"], **VEG_PARAMS), s("a2", "mask_clouds_scl", ["src:t2b"], **VEG_PARAMS),
        s("c1", "temporal_median_composite", ["a1", "a2"]),
        s("s5", "scale_reflectance", ["c1"]), s("s6", "compute_ndvi", ["s5"]),
        s("s7", "raster_difference", ["s3", "s6"]), s("s8", "threshold_change", ["s7"], t=0.2)]}


def edit(plan, fn):
    p = copy.deepcopy(plan)
    fn(p)
    return p


def drop_step(plan, step_id, rewire_to):
    """Remove a step and point its consumers at `rewire_to`."""
    def f(p):
        p["steps"] = [x for x in p["steps"] if x["id"] != step_id]
        for x in p["steps"]:
            x["inputs"] = [rewire_to if r == step_id else r for r in x["inputs"]]
    return edit(plan, f)


def water_nd(a="B3", b="B8", index="NDWI"):
    """Water map through the generic band-parameterized operator (Earth-Bench style binding)."""
    return {"goal": "WaterMap", "steps": [
        s("s1", "mask_clouds_scl", ["src:t1"]), s("s2", "scale_reflectance", ["s1"]),
        s("s3", "compute_nd", ["s2"], index=index, a=a, b=b), s("s4", "threshold_water", ["s3"], t=0.0)]}
