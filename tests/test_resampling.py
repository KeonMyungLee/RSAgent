"""Resampling after a reprojection, misplaced alignment, and areas that depend on the interpolation method."""
import copy

import numpy as np
import pytest

from rspkg import Compiler, opa, plans as P, rsfault as RF
from rspkg.executor import execute
from rspkg.orchestrator import CONFIGS, Orchestrator
from rspkg.synth import make_scene
from rspkg.tools import mask_clouds_scl, reproject, resample_to_10m


@pytest.fixture(scope="module")
def tasks():
    return {t.fault: t for t in RF.build_tasks(seeds=(1,))}


def test_resample_keeps_position_after_reprojection():
    r = reproject(reproject(make_scene("2026-05-01", seed=1), "EPSG:32651"), "EPSG:32652")
    x = resample_to_10m(r)
    assert {a.shape for a in x.bands.values()} == {r.bands["B4"].shape}
    a = np.isnan(mask_clouds_scl(x, P.VEG_MASK).bands["B4"])
    b = np.isnan(mask_clouds_scl(r, P.VEG_MASK).bands["B4"])
    assert (a == b).all()


def test_resample_is_plain_repeat_on_native_grids():
    r = make_scene("2026-05-01", seed=1)
    assert np.array_equal(resample_to_10m(r).bands["SCL"], np.repeat(np.repeat(r.bands["SCL"], 2, 0), 2, 1), equal_nan=True)


def test_alignment_on_a_stack_is_moved_to_the_index(kg, policies, tasks):
    t = tasks["F01 crs mismatch"]

    def f(p):
        p["steps"][3:3] = [P.s("r", "reproject", ["src:t2"], target_crs="EPSG:32652"), P.s("al", "align_to_reference", ["src:t1", "r"])]
        next(s for s in p["steps"] if s["id"] == "s4")["inputs"] = ["al"]
    tr = Orchestrator(kg, policies).run(P.edit(t.plan, f), copy.deepcopy(t.sources), t.rasters, {}, CONFIGS["full"])
    al = [s for s in tr.plan["steps"] if s["operator"] == "align_to_reference"]
    assert len(al) == 1 and al[0]["id"] != "al"          # moved from the stack to the index
    # the small synthetic change is then stopped by the stability rule, not by the type error
    assert tr.status == "escalated" and tr.runtime_violations[-1]["condition"] == "C_resampling_stable"


def test_fragile_area_stops_the_run(kg, policies, tmp_path, tasks):
    """Isolated one-pixel changes do not survive interpolation; a run on them must stop, in both policy variants."""
    c = tasks["C0 clean veg-area"]
    t1, t2 = c.rasters["t1"], copy.deepcopy(c.rasters["t1"])
    t2.meta["date"] = c.rasters["t2"].meta["date"]
    t2.bands["B8"][::4, ::4] = t2.bands["B4"][::4, ::4]
    plan = P.edit(c.plan, lambda p: (p["steps"].insert(6, P.s("al", "align_to_reference", ["s3", "s6"])),
                                     p["steps"][7].update(inputs=["s3", "al"])))
    rasters = {"t1": t1, "t2": reproject(t2, "EPSG:32651")}
    Compiler(kg).write_data_driven(tmp_path)
    for pol in (policies, tmp_path):
        assert "C_resampling_stable" in {v["condition"] for v in execute(plan, rasters, kg, policy_dir=pol)["violations"]}


def test_sensitivity_is_zero_without_interpolation(kg, policies, tasks):
    c = tasks["C0 clean veg-area"]
    rec = execute(c.plan, c.rasters, kg, policy_dir=policies)["records"][-1]
    assert rec["output"]["stats"]["resampling_sensitivity"] == 0


def test_aligned_raster_is_labelled_with_the_reference_crs():
    """Pixels on the reference grid with the target's CRS name made a second alignment come out empty."""
    from rspkg import tools as T
    from rspkg.synth import make_scene
    ref = T.compute_ndvi(T.scale_reflectance(make_scene("2026-05-01", seed=1)))
    late = T.scale_reflectance(make_scene("2026-08-01", veg_loss=True, seed=2))
    once = T.align_to_reference(ref, T.compute_ndvi(T.reproject(late, "EPSG:4326")))
    assert once.meta["crs"] == ref.meta["crs"] and once.meta["transform"] == ref.meta["transform"]
    assert once.meta["date"] == "2026-08-01"                      # everything else still describes the target
    twice = T.align_to_reference(ref, once)
    assert np.allclose(twice.bands["NDVI"], once.bands["NDVI"], atol=1e-5, equal_nan=True)
    assert T.raster_difference(once, ref).meta["crs"] == ref.meta["crs"]


def _coarse(r):
    """The same acquisition delivered with every band at 20 m."""
    r = copy.deepcopy(r)
    for b in r.bands:
        if r.transforms[b].a == 10:
            r.bands[b], r.transforms[b] = r.bands[b][::2, ::2], r.transforms["B5"]
    from rspkg.tools import _new
    return _new(r.bands, r.transforms, r.meta)


@pytest.mark.parametrize("coarse", ["t1", "t2"])
def test_aligned_scene_of_another_pixel_size_is_accepted(kg, policies, coarse):
    """The graph predicts the reference's pixel size after an alignment, as the tool returns it; it used to keep the target's."""
    from rspkg.synth import static_meta
    ras = {"t1": make_scene("2026-05-01", seed=1), "t2": make_scene("2026-08-01", veg_loss=True, seed=101)}
    ras[coarse] = _coarse(ras[coarse])
    srcs = {n: static_meta(r) for n, r in ras.items()}

    def align(p):
        i = next(k for k, s in enumerate(p["steps"]) if s["id"] == "s7")
        p["steps"].insert(i, P.s("g1", "align_to_reference", ["s3", "s6"]))
        p["steps"][i + 1]["inputs"] = ["s3", "g1"]

    plan = P.edit(P.veg_change_area(), align)
    out = {s["id"]: s["output"] for s in kg.propagate(plan, srcs)["plan"]["steps"]}
    assert out["g1"]["resolution_m"] == out["s3"]["resolution_m"] == {"NDVI": 20.0 if coarse == "t1" else 10.0}
    tr = Orchestrator(kg, policies).run(plan, srcs, ras, {}, CONFIGS["full"])
    assert tr.status == "success" and tr.edits == [] and RF.truth_ok("AreaReport", tr.output)[0]
    blocked = Orchestrator(kg, policies).run(P.veg_change_area(), srcs, ras, {}, CONFIGS["static_only"])      # not aligned
    assert "C_same_res" in {v["condition"] for v in blocked.static_violations}


def test_predicted_pixel_size_after_alignment_is_per_band(kg):
    a = {"type": "S2_L2A_stack", "bands": ["B4", "B5"], "resolution_m": {"B4": 10.0, "B5": 20.0}, "crs": "EPSG:32652"}
    b = {**a, "resolution_m": {"B4": 1e-4, "B5": 2e-4}, "crs": "EPSG:4326"}
    assert kg.apply_effects("align_to_reference", [a, b])["resolution_m"] == {"B4": 10.0, "B5": 20.0}
    ndvi, ndwi = ({"type": "IndexRaster", "bands": [n], "resolution_m": {n: r}} for n, r in (("NDVI", 10.0), ("NDWI", 20.0)))
    assert kg.apply_effects("align_to_reference", [ndvi, ndwi])["resolution_m"] == {"NDWI": 10.0}
