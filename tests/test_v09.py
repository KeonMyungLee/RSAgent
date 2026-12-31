"""v0.9 additions: mask consistency (C_same_mask), BOA-offset convention (C_boa_native), grid-aware SCL masking."""
import copy

import numpy as np
from affine import Affine

from rspkg import plans as P
from rspkg import rsfault as RF
from rspkg import opa
from rspkg.orchestrator import CONFIGS, Orchestrator
from rspkg.synth import make_scene, static_meta
from rspkg.tools import _derive_meta, mask_clouds_scl, reproject, restore_boa_offset


def _offset_applied(r):
    s = copy.deepcopy(r)
    for b in s.bands:
        if b != "SCL":
            s.bands[b] = s.bands[b] - 1000.0
    s.meta = dict(_derive_meta(s), boa_offset="applied")
    return s


def test_boa_offset_static_detection_and_repair(kg, policies):
    t = {x.fault: x for x in RF.build_tasks(seeds=(1,))}["C0 clean veg-area"]
    a = _offset_applied(t.rasters["t2"])
    srcs = dict(t.sources, t2=static_meta(a))
    viol = {v["condition"] for v in opa.static_violations(policies, kg.propagate(t.plan, srcs))}
    assert viol == {"C_boa_native"}
    tr = Orchestrator(kg, policies).run(copy.deepcopy(t.plan), srcs, {"t1": t.rasters["t1"], "t2": a}, {}, CONFIGS["full"])
    assert [e["operator"] for e in tr.edits] == ["restore_boa_offset"]
    assert RF.truth_ok(t.plan["goal"], tr.output)[0]


def test_restore_boa_offset_inverts_shift():
    r = make_scene("2026-05-01", seed=3)
    back = restore_boa_offset(_offset_applied(r))
    assert back.meta["boa_offset"] == "native"
    assert np.allclose(back.bands["B4"], r.bands["B4"], equal_nan=True)


def test_inserted_mask_takes_sibling_parameters(kg, policies):
    t = {x.fault: x for x in RF.build_tasks(seeds=(1,))}["F04 no mask, cloudy"]
    tr = Orchestrator(kg, policies).run(copy.deepcopy(t.plan), copy.deepcopy(t.sources), t.rasters, {}, CONFIGS["full"])
    masks = [s for s in tr.plan["steps"] if s["operator"] == "mask_clouds_scl"]
    assert len(masks) == 2 and masks[0].get("params") == masks[1].get("params") == {"classes": P.VEG_MASK, "water_buffer": P.SHORE_BUFFER_M}
    assert [e["action"] for e in tr.edits] == ["insert"]      # inserted with the settings, no second edit


def test_scl_mask_on_non_integer_grid_ratio():
    r = reproject(make_scene("2026-08-01", seed=2, cloud_frac=0.3), "EPSG:32651")
    m = mask_clouds_scl(r)            # 10 m and 20 m grids no longer 2:1 after reprojection
    assert m.bands["B4"].shape == r.bands["B4"].shape and np.isnan(m.bands["B4"]).any()


def test_runtime_negative_reflectance_corrects_offset_metadata(kg, policies):
    """Catalog says native, values are already offset-shifted: the runtime check corrects the metadata."""
    t = {x.fault: x for x in RF.build_tasks(seeds=(1,))}["C0 clean veg-area"]
    a = _offset_applied(t.rasters["t2"])
    a.meta["boa_offset"] = "native"                    # wrong flag, as on some archive items
    tr = Orchestrator(kg, policies).run(copy.deepcopy(t.plan), copy.deepcopy(t.sources),
                                        {"t1": t.rasters["t1"], "t2": a}, {}, CONFIGS["full"])
    acts = [e["action"] for e in tr.edits]
    assert "correct_source_metadata" in acts and "insert" in acts
    assert RF.truth_ok(t.plan["goal"], tr.output)[0]


def test_already_scaled_input_still_removes_scaling(kg, policies):
    t = {x.fault: x for x in RF.build_tasks(seeds=(1,))}["R1 already-scaled input"]
    tr = Orchestrator(kg, policies).run(copy.deepcopy(t.plan), copy.deepcopy(t.sources), t.rasters, {}, CONFIGS["full"])
    assert "remove_step" in [e["action"] for e in tr.edits]
    assert RF.truth_ok(t.plan["goal"], tr.output)[0]


def test_retype_water_threshold_on_index_difference(kg, policies):
    """An LLM plan that thresholds an index difference with threshold_water is retyped to threshold_change."""
    t = {x.fault: x for x in RF.build_tasks(seeds=(1,))}["C0 clean veg-area"]
    plan = copy.deepcopy(t.plan)
    th = next(s for s in plan["steps"] if s["operator"] == "threshold_change")
    th["operator"] = "threshold_water"
    tr = Orchestrator(kg, policies).run(plan, copy.deepcopy(t.sources), t.rasters, {}, CONFIGS["full"])
    assert [e["action"] for e in tr.edits] == ["retype"] and tr.edits[0]["to"] == "threshold_change"
    assert RF.truth_ok(t.plan["goal"], tr.output)[0]


def test_retype_escalates_at_last_step(kg, policies):
    t = {x.fault: x for x in RF.build_tasks(seeds=(1,))}["C0 clean veg-area"]
    plan = copy.deepcopy(t.plan)
    plan["steps"] = [s for s in plan["steps"] if s["operator"] != "zonal_change_area"]
    plan["steps"][-1]["operator"] = "threshold_water"
    tr = Orchestrator(kg, policies).run(plan, copy.deepcopy(t.sources), t.rasters, {}, CONFIGS["full"])
    assert tr.status != "success" or not any(e["action"] == "retype" for e in tr.edits)


def test_wrong_boa_offset_parameter_is_reset(kg, policies):
    """U4: scaling native L2A with boa_add_offset=0 is caught statically and reset to the KG default."""
    from rspkg import unseen as U
    t = next(x for x in U.build_tasks(seeds=(1,)) if x.fault.startswith("U4"))
    tr = Orchestrator(kg, policies).run(copy.deepcopy(t.plan), copy.deepcopy(t.sources), t.rasters, {}, CONFIGS["full"])
    assert any(e["action"] == "set_param_default" and e["param"] == "boa_add_offset" for e in tr.edits)
    assert RF.truth_ok(t.plan["goal"], tr.output)[0]
