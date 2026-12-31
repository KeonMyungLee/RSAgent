"""Runtime verification on real (synthetic) rasters + KG fidelity (drift) checks."""
import pytest

from rspkg import opa
from rspkg import plans as P
from rspkg.executor import MetaLogger, execute
from rspkg.repairer import Repairer
from rspkg.synth import make_scene, shift_grid, static_meta

TRUE_LOSS_M2 = 16 * 16 * 100.0  # 16x16 block of 10 m pixels


def scenes(**kw):
    t1 = make_scene("2026-05-01", seed=1, **kw.get("t1", {}))
    t2 = make_scene("2026-08-01", veg_loss=True, seed=2, **kw.get("t2", {}))
    return {"t1": t1, "t2": t2}


@pytest.mark.parametrize("plan", [P.veg_change_area(), P.burn_scar(), P.water_map()], ids=["veg-area", "burn", "water"])
def test_clean_runs_have_no_violations_and_no_drift(kg, policies, tmp_path, plan):
    res = execute(plan, scenes(), kg, MetaLogger(tmp_path), policies)
    assert res["violations"] == []
    assert all(r["drift"] == {} for r in res["records"]), [r["drift"] for r in res["records"]]


def test_clean_area_close_to_truth(kg, policies, tmp_path):
    res = execute(P.veg_change_area(), scenes(), kg, MetaLogger(tmp_path), policies)
    area = res["records"][-1]["report"]["changed_area_m2"]
    assert abs(area - TRUE_LOSS_M2) / TRUE_LOSS_M2 < 0.05


def test_log_file_is_jsonl(kg, policies, tmp_path):
    lg = MetaLogger(tmp_path, run_id="t")
    execute(P.water_map(), scenes(), kg, lg, policies)
    import json
    lines = lg.path.read_text().splitlines()
    assert len(lines) == 4 and all(json.loads(l)["run_id"] == "t" for l in lines)


def _static_ok(kg, policies, plan, sc):
    sin = kg.propagate(plan, {k: static_meta(v) for k, v in sc.items()})
    return opa.static_violations(policies, sin) == []


def test_R1_already_scaled_input(kg, policies, tmp_path):
    sc = scenes(t1=dict(already_scaled=True))
    assert _static_ok(kg, policies, P.veg_change_area(), sc)        # metadata lies: invisible statically
    res = execute(P.veg_change_area(), sc, kg, MetaLogger(tmp_path), policies)
    # v0.9: the negative-reflectance check fires too; the repairer acts on C_reflectance_plausible first
    assert sorted((v["node"], v["condition"]) for v in res["violations"]) == [
        ("s2", "C_reflectance_nonneg"), ("s2", "C_reflectance_plausible")]


def test_R2_cloudy_scene_warns(kg, policies, tmp_path):
    sc = scenes(t2=dict(cloud_frac=0.6))
    res = execute(P.veg_change_area(), sc, kg, MetaLogger(tmp_path), policies)
    got = {(v["node"], v["condition"], v["severity"]) for v in res["violations"]}
    assert got == {("s4", "C_masked_nodata", "warning"), ("s6", "C_index_nodata", "warning")}
    masked = [v for v in res["violations"] if v["condition"] == "C_masked_nodata"][0]
    assert masked["enablers"] == ["temporal_median_composite"]


def test_R3_grid_shift_same_crs(kg, policies, tmp_path):
    sc = scenes()
    sc["t2"] = shift_grid(sc["t2"], 20.0)
    assert _static_ok(kg, policies, P.veg_change_area(), sc)
    res = execute(P.veg_change_area(), sc, kg, MetaLogger(tmp_path), policies)
    assert [(v["node"], v["condition"]) for v in res["violations"]] == [("s7", "C_same_grid")]


def test_R4_composite_repairs_cloud_gap(kg, policies, tmp_path):
    cloudy = make_scene("2026-08-01", veg_loss=True, cloud_frac=0.6, seed=2)
    clear = make_scene("2026-08-06", veg_loss=True, seed=3)
    sc = {"t1": make_scene("2026-05-01", seed=1), "t2a": cloudy, "t2b": clear}
    res = execute(P.composite_veg_change(), sc, kg, MetaLogger(tmp_path), policies)
    assert [v for v in res["violations"] if v["node"] in ("c1", "s6")] == []
    assert all(r["drift"] == {} for r in res["records"])


def _composite_repair(kg, policies, cloud_t2, cloud_alt):
    """Cloudy t2 -> the Repairer composites it with t2b; returns the repaired plan and its execution."""
    alt = make_scene("2026-08-06", veg_loss=True, cloud_frac=cloud_alt, seed=3)
    sc = {**scenes(t2=dict(cloud_frac=cloud_t2)), "t2b": alt}
    plan, srcs = P.veg_change_area(), {k: static_meta(sc[k]) for k in ("t1", "t2")}
    first = execute(plan, sc, kg, None, policies)
    v = [{**x, "_compose": True} for x in first["violations"] if x["condition"] == "C_masked_nodata"]   # force the fallback
    assert [x["node"] for x in v] == ["s4"]                         # a lone cloudy scene still warns
    rr = Repairer(kg).repair(plan, srcs, v, {"t2b": {**static_meta(alt), "slot": "t2"}}, kg.propagate(plan, srcs))
    return rr.plan, execute(rr.plan, sc, kg, None, policies)


def test_composite_clears_the_cloud_warning_of_its_input(kg, policies):
    plan, res = _composite_repair(kg, policies, 0.6, 0.0)
    assert [v["condition"] for v in res["violations"]] == []
    deferred = {r["step_id"]: [v["condition"] for v in r["deferred_warnings"]] for r in res["records"] if "deferred_warnings" in r}
    assert deferred == {"s4": ["C_masked_nodata"]}                   # kept in the log, not raised
    masks = [s.get("params") for s in plan["steps"] if s["operator"] == "mask_clouds_scl"]
    assert len(masks) == 3 and masks[0] == masks[1] == masks[2]      # the added scene is masked the same way


def test_composite_that_stays_cloudy_is_still_flagged(kg, policies):
    plan, res = _composite_repair(kg, policies, 0.8, 0.7)
    comp = next(s["id"] for s in plan["steps"] if s["operator"] == "temporal_median_composite")
    assert [v["node"] for v in res["violations"] if v["condition"] == "C_masked_nodata"] == [comp]
