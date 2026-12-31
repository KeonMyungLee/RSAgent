"""threshold_loss, the input order of raster_difference, and the goal-directed choice between change operators."""
import copy

import pytest

from rspkg import opa, plans as P, rsfault as RF
from rspkg.orchestrator import CONFIGS, Orchestrator


@pytest.fixture(scope="module")
def clean():
    return next(t for t in RF.build_tasks(seeds=(1,)) if t.fault == "C0 clean veg-area")


def _plan(clean, op, swap=False):
    plan = copy.deepcopy(clean.plan)
    plan["goal"] = "VegetationLossArea"
    for s in plan["steps"]:
        if s["operator"] == "threshold_change":
            s["operator"] = op
        if s["operator"] == "raster_difference" and swap:
            s["inputs"] = s["inputs"][::-1]
    return plan


def _run(kg, policies, clean, plan, cfg="full"):
    return Orchestrator(kg, policies).run(plan, copy.deepcopy(clean.sources), clean.rasters, {}, CONFIGS[cfg])


def test_loss_plan_is_clean_and_correct(kg, policies, clean):
    tr = _run(kg, policies, clean, _plan(clean, "threshold_loss"))
    assert tr.status == "success" and tr.edits == [] and RF.truth_ok(clean.goal, tr.output)[0]


def test_reversed_difference_is_silent_without_checks_and_repaired_with(kg, policies, clean):
    plan = _plan(clean, "threshold_loss", swap=True)
    bad = _run(kg, policies, clean, copy.deepcopy(plan), "no_verify")
    assert bad.status == "success" and not RF.truth_ok(clean.goal, bad.output)[0]
    vs = opa.static_violations(policies, kg.propagate(plan, clean.sources))
    assert [v["condition"] for v in vs] == ["C_date_order"]
    tr = _run(kg, policies, clean, plan)
    assert [e["action"] for e in tr.edits] == ["swap_inputs"] and RF.truth_ok(clean.goal, tr.output)[0]


def test_retype_with_reversed_inputs(kg, policies, clean):
    tr = _run(kg, policies, clean, _plan(clean, "threshold_water", swap=True))
    assert [e["action"] for e in tr.edits] == ["swap_inputs", "retype"] and RF.truth_ok(clean.goal, tr.output)[0]


def test_retype_follows_goal_direction(kg):
    from rspkg.repairer import Repairer
    plan = {"steps": [{"id": "w", "operator": "threshold_water", "inputs": ["d"], "params": {"t": 0.2}},
                      {"id": "a", "operator": "zonal_change_area", "inputs": ["w"]}]}
    for goal, want in (("VegetationLossArea", "threshold_loss"), ("VegetationChangeArea", "threshold_change"),
                       ("VegetationChangeMap", "threshold_change")):
        p, log = dict(copy.deepcopy(plan), goal=goal), []
        assert Repairer(kg)._retype(p, {"node": "w", "observed": "IndexDelta", "condition": "T_input_type"}, log)[1] is None
        assert log[0]["to"] == want


def test_data_driven_policy_agrees_on_date_order(kg, policies, clean, tmp_path):
    from rspkg import Compiler
    Compiler(kg).write_data_driven(tmp_path)
    sin = kg.propagate(_plan(clean, "threshold_loss", swap=True), clean.sources)
    key = lambda vs: [(v["condition"], v["node"], v["observed"]) for v in vs]
    assert key(opa.static_violations(tmp_path, sin)) == key(opa.static_violations(policies, sin)) != []


@pytest.mark.parametrize("goal, op", [("VegetationLossArea", "threshold_loss"), ("VegetationChangeArea", "threshold_change")])
def test_planner_picks_the_operator_of_the_goal_direction(kg, policies, clean, goal, op):
    from rspkg.planner import Planner
    res = Planner(kg, policies).plan({"goal": goal, "sources": copy.deepcopy(clean.sources), "params": {"t": 0.2}})
    ops = [s["operator"] for s in res.plan["steps"]]
    assert op in ops and len({"threshold_loss", "threshold_change"} & set(ops)) == 1
    tr = Orchestrator(kg, policies).run(res.plan, copy.deepcopy(clean.sources), clean.rasters, {}, CONFIGS["full"])
    assert tr.status == "success" and RF.truth_ok(goal, tr.output)[0]


@pytest.mark.parametrize("goal, wrong, right, cond", [
    ("VegetationLossArea", "threshold_change", "threshold_loss", "G_dir_loss"),
    ("VegetationChangeArea", "threshold_loss", "threshold_change", "G_dir_both")])
def test_threshold_direction_must_match_goal(kg, policies, clean, goal, wrong, right, cond):
    plan = dict(_plan(clean, wrong), goal=goal)
    assert [v["condition"] for v in opa.static_violations(policies, kg.propagate(plan, clean.sources))] == [cond]
    tr = _run(kg, policies, clean, plan)
    assert [(e["action"], e.get("to")) for e in tr.edits] == [("replace_producer", right)]
    assert tr.status == "success" and RF.truth_ok(goal, tr.output)[0]
