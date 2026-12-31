"""Vegetation goals need water and its shoreline masked; the shore buffer is in metres."""
import copy

import numpy as np
import pytest

from rspkg import Compiler, opa, plans as P, rsfault as RF
from rspkg.orchestrator import CONFIGS, Orchestrator
from rspkg.synth import make_scene
from rspkg.tools import mask_clouds_scl, resample_to_10m


@pytest.fixture(scope="module")
def clean():
    return next(t for t in RF.build_tasks(seeds=(1,)) if t.fault == "C0 clean veg-area")


def _no_water(plan, **params):
    return P.edit(plan, lambda p: [x.update(params=dict(params)) for x in p["steps"] if x["operator"] == "mask_clouds_scl"])


def test_buffer_is_the_same_distance_at_10_and_20_m():
    r = make_scene("2026-05-01", seed=1)
    a = mask_clouds_scl(r, P.VEG_MASK, 20).bands["B4"]
    b = mask_clouds_scl(resample_to_10m(r), P.VEG_MASK, 20).bands["B4"]
    assert (np.isnan(a) == np.isnan(b)).all() and np.isnan(a).sum() > np.isnan(mask_clouds_scl(r, P.VEG_MASK).bands["B4"]).sum()


@pytest.mark.parametrize("params, expected", [({}, {"G_water_masked", "G_shore_buffer"}),
                                              ({"classes": P.VEG_MASK}, {"G_shore_buffer"})])
def test_missing_water_mask_is_found_and_repaired_on_both_dates(kg, policies, tmp_path, clean, params, expected):
    plan = _no_water(P.to_loss(clean.plan), **params)
    sin = kg.propagate(plan, clean.sources)
    assert {v["condition"] for v in opa.static_violations(policies, sin)} == expected
    Compiler(kg).write_data_driven(tmp_path)
    assert {v["condition"] for v in opa.static_violations(tmp_path, sin)} == expected
    tr = Orchestrator(kg, policies).run(plan, copy.deepcopy(clean.sources), clean.rasters, {}, CONFIGS["full"])
    masks = [s["params"] for s in tr.plan["steps"] if s["operator"] == "mask_clouds_scl"]
    assert masks == [P.VEG_PARAMS] * 2 and tr.status == "success" and RF.truth_ok(plan["goal"], tr.output)[0]


@pytest.mark.parametrize("fault, err", [("F19 water not masked, lake rises", 1.0), ("F20 shore not masked, lake rises", 0.5625)])
def test_rising_lake_counts_as_loss_without_the_rules(kg, policies, fault, err):
    t = next(t for t in RF.build_tasks(seeds=(1,)) if t.fault == fault)
    rows = {r["config"]: r for r in RF.run([t], configs=("no_verify", "full"), kg=kg, policy_dir=policies)}
    assert rows["no_verify"]["outcome"] == "silent_error" and rows["no_verify"]["score"] == pytest.approx(err, abs=0.02)
    assert rows["full"]["outcome"] == "correct"


def test_water_goal_does_not_need_it(kg, policies, clean):
    assert opa.static_violations(policies, kg.propagate(P.water_map(), clean.sources)) == []


def test_burn_goal_needs_water_mask_and_nbr_drop(kg, policies, clean):
    """The burn plan as it was before: no water mask, change in either direction."""
    old = P.edit(_no_water(P.burn_scar()), lambda p: p["steps"][-1].update(operator="threshold_change"))
    assert {v["condition"] for v in opa.static_violations(policies, kg.propagate(old, clean.sources))} \
        == {"G_water_masked", "G_shore_buffer", "G_dir_loss"}
    tr = Orchestrator(kg, policies).run(old, copy.deepcopy(clean.sources), clean.rasters, {}, CONFIGS["full"])
    assert [(s["operator"], s.get("params")) for s in tr.plan["steps"]] == [(s["operator"], s.get("params")) for s in P.burn_scar()["steps"]]
    assert tr.status == "success" and RF.truth_ok("BurnScarMap", tr.output)[0]
