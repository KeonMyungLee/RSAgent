"""Static fault injection: each case must raise exactly the expected set of conditions."""
import pytest

from rspkg import opa
from rspkg import plans as P
from rspkg.synth import make_scene, static_meta


def src(**kw):
    t1 = static_meta(make_scene("2026-05-01", seed=1, **kw.get("t1", {})))
    t2 = static_meta(make_scene("2026-08-01", veg_loss=True, seed=2, **kw.get("t2", {})))
    t1.update(kw.get("t1_meta", {}))
    t2.update(kw.get("t2_meta", {}))
    return {"t1": t1, "t2": t2}


def ids(kg, policies, plan, sources):
    return {v["condition"] for v in opa.static_violations(policies, kg.propagate(plan, sources))}


@pytest.mark.parametrize("plan", [P.veg_change_area(), P.burn_scar(), P.water_map()], ids=["veg-area", "burn", "water"])
def test_clean_plans_pass(kg, policies, plan):
    assert ids(kg, policies, plan, src()) == set()


def _reproject_both(plan, crs):
    def f(p):
        steps = []
        for x in p["steps"]:
            steps.append(x)
            if x["id"] in ("s2", "s5"):
                steps.append(P.s("p" + x["id"], "reproject", [x["id"]], target_crs=crs))
        for x in steps:
            x["inputs"] = [{"s2": "ps2", "s5": "ps5"}.get(r, r) if not x["id"].startswith("p") else r for r in x["inputs"]]
        p["steps"] = steps
    return P.edit(plan, f)


FAULTS = {
    "F01 crs mismatch":        (P.veg_change_area(), dict(t2_meta={"crs": "EPSG:32651"}), {"C_same_crs"}),
    "F02 missing NIR band":    (P.veg_change_area(), dict(t1=dict(drop_bands=("B8",))), {"C_bands_ndvi"}),
    "F03 mixed resolution":   (P.burn_scar(resample=False), {}, {"C_res_nbr"}),
    "F04 no mask (branch 1)": (P.drop_step(P.veg_change_area(), "s1", "src:t1"), {}, {"P_mask_before_index", "C_same_mask", "C_same_mask_buffer",
                                "G_water_masked", "G_shore_buffer"}),  # unmasked branch also differs in mask classes; the output follows branch 1
    "F05 no mask (branch 2)": (P.drop_step(P.veg_change_area(), "s4", "src:t2"), {}, {"P_mask_before_index", "C_same_mask", "C_same_mask_buffer"}),
    "F06 double scaling":     (P.edit(P.veg_change_area(), lambda p: (
                                  p["steps"].insert(2, P.s("x", "scale_reflectance", ["s2"])),
                                  p["steps"][3]["inputs"].__setitem__(0, "x"))), {}, {"C_not_scaled"}),
    "F07 area in degrees":    (_reproject_both(P.veg_change_area(), "EPSG:4326"), {}, {"C_projected_crs"}),
    "F08 NDVI for water":     (P.water_map("compute_ndvi"), {}, {"C_index_is_ndwi"}),
    "F09 threshold range":    (P.veg_change_area(t=3.0), {}, {"C_t_change"}),
    "F10 goal mismatch":      (P.edit(P.veg_change_area(), lambda p: (p.update(goal="BurnScarMap"), p["steps"].pop())),
                               {}, {"G_burn_index", "G_dir_loss"}),      # a two-sided threshold does not map a burn either
    "F11 same date":          (P.veg_change_area(), dict(t2_meta={"date": "2026-05-01"}), {"C_distinct_dates"}),
    "F12 index mismatch":     (P.edit(P.veg_change_area(), lambda p: p["steps"][5].update(operator="compute_ndwi")),
                               {}, {"C_same_index"}),
    "F13 type error":         (P.edit(P.veg_change_area(), lambda p: p["steps"].insert(3, P.s("y", "compute_ndvi", ["s3"]))),
                               {}, {"T_input_type"}),
}


@pytest.mark.parametrize("name", FAULTS)
def test_static_fault_detected_exactly(kg, policies, name):
    plan, kw, expected = FAULTS[name]
    assert ids(kg, policies, plan, src(**kw)) == expected


def test_violation_localizes_node_and_derives_hint(kg, policies):
    plan = P.burn_scar(resample=False)
    vs = opa.static_violations(policies, kg.propagate(plan, src()))
    assert {v["node"] for v in vs} == {"s3", "s6"}
    assert all(v["enablers"] == ["resample_to_10m"] for v in vs)
    assert all(v["observed"] == {"B8": 10.0, "B12": 20.0} or v["observed"] == {"B8": 10, "B12": 20} for v in vs)


def test_type_cascade_is_collapsed(kg, policies):
    plan, kw, _ = FAULTS["F13 type error"]
    raw = opa.static_violations(policies, kg.propagate(plan, src(**kw)), collapse=False)
    assert {v["condition"] for v in raw} == {"T_input_type", "C_bands_ndvi"}


def test_composite_rules(kg, policies):
    plan = P.composite_veg_change()
    srcs = src()
    srcs["t2a"], srcs["t2b"] = srcs["t2"], dict(srcs["t2"], date="2026-08-06")
    assert ids(kg, policies, plan, srcs) == set()
    single = P.edit(plan, lambda p: p["steps"][5].update(inputs=["a1"]))
    assert ids(kg, policies, single, srcs) == {"C_min_inputs_composite"}
    unmasked = P.edit(plan, lambda p: p["steps"][5].update(inputs=["src:t2a", "src:t2b"]))
    # both the flag rule and the lineage-aware ordering rule see the same root cause (and the difference then sees masked vs unmasked inputs)
    assert ids(kg, policies, unmasked, srcs) == {"C_cloud_masked", "P_mask_before_index", "C_same_mask", "C_same_mask_buffer"}
