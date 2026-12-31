"""An acquisition added by the repairer must reach the composite in the same radiometric state as the original."""
import copy

import pytest

from rspkg import rsfault as RF
from rspkg.orchestrator import CONFIGS, Config, Orchestrator
from rspkg.repairer import Repairer


class Compositing(Repairer):
    """The fallback of the cloudy-scene repair: composite straight away."""

    def repair(self, plan, sources, violations, *a, **k):
        return super().repair(plan, sources, [{**v, "_compose": True} for v in violations], *a, **k)


NDVI_TAIL = [
    {"id": "d", "operator": "raster_difference", "inputs": ["n1", "n2"]},
    {"id": "c", "operator": "threshold_change", "inputs": ["d"], "params": {"t": 0.2}},
    {"id": "a", "operator": "zonal_change_area", "inputs": ["c"]},
]


def _branch(i, order):
    ref, steps = f"src:t{i}", []
    for op in order:
        steps.append({"id": f"{op[0]}{i}", "operator": op, "inputs": [ref]})
        ref = f"{op[0]}{i}"
    return steps + [{"id": f"n{i}", "operator": "compute_ndvi", "inputs": [ref]}]


@pytest.mark.parametrize("order", [("scale_reflectance", "resample_to_10m", "mask_clouds_scl"),
                                   ("resample_to_10m", "mask_clouds_scl", "scale_reflectance")],
                         ids=["scale-first", "mask-first"])
def test_use_alternative_keeps_scaling(kg, policies, order):
    t = next(t for t in RF.build_tasks(seeds=(1,)) if t.fault.startswith("R2"))
    plan = {"goal": t.goal, "steps": _branch(1, order) + _branch(2, order) + copy.deepcopy(NDVI_TAIL)}
    tr = Orchestrator(kg, policies).run(plan, copy.deepcopy(t.sources), t.rasters, copy.deepcopy(t.catalog_meta),
                                        Config("compose", external_repairer=Compositing(kg)))
    assert any(e["action"] == "use_alternative" for e in tr.edits)
    ok, err = RF.truth_ok(t.goal, tr.output)
    assert tr.status == "success" and ok, (tr.status, err)
    comp = next(s for s in kg.propagate(tr.plan, tr.sources)["plan"]["steps"]
                if s["operator"] == "temporal_median_composite")
    assert len({m.get("scaled") for m in comp["inputs"]}) == 1


def test_min_inputs_keeps_scaling(kg):
    t = next(t for t in RF.build_tasks(seeds=(1,)) if t.fault.startswith("R2"))
    plan = {"goal": t.goal, "steps": [
        {"id": "s", "operator": "scale_reflectance", "inputs": ["src:t2"]},
        {"id": "m", "operator": "mask_clouds_scl", "inputs": ["s"]},
        {"id": "k", "operator": "temporal_median_composite", "inputs": ["m"]}]}
    v = {"node": "k", "input": None, "condition": "C_min_inputs_composite", "template": "min_inputs", "args": {},
         "enablers": [], "severity": "error", "repair": {"action": "reselect_source"}}
    rr = Repairer(kg).repair(plan, t.sources, [v], t.catalog_meta, kg.propagate(plan, t.sources))
    comp = kg.propagate(rr.plan, rr.sources)["plan"]["steps"][-1]
    assert [m.get("scaled") for m in comp["inputs"]] == [True, True]


@pytest.mark.parametrize("scaled_first", [True, False])
def test_mixed_scaling_in_composite_is_caught_and_repaired(kg, policies, scaled_first):
    """A plan (e.g. from an LLM) that composites scaled reflectance with raw DN."""
    from rspkg import opa
    t = next(t for t in RF.build_tasks(seeds=(1,)) if t.fault.startswith("R2"))
    srcs = dict(copy.deepcopy(t.sources), t2b=copy.deepcopy(t.catalog_meta["t2b"]))
    plan = {"goal": t.goal, "steps": _branch(1, ("mask_clouds_scl", "scale_reflectance")) + [
        {"id": "m2", "operator": "mask_clouds_scl", "inputs": ["src:t2"]},
        {"id": "s2", "operator": "scale_reflectance", "inputs": ["m2"]},
        {"id": "m3", "operator": "mask_clouds_scl", "inputs": ["src:t2b"]},
        {"id": "k", "operator": "temporal_median_composite", "inputs": ["s2", "m3"] if scaled_first else ["m3", "s2"]},
        {"id": "n2", "operator": "compute_ndvi", "inputs": ["k"]}] + copy.deepcopy(NDVI_TAIL)}
    assert "C_same_scaled" in {v["condition"] for v in opa.static_violations(policies, kg.propagate(plan, srcs))}
    tr = Orchestrator(kg, policies).run(plan, srcs, t.rasters, {}, CONFIGS["full"])
    assert tr.status == "success" and RF.truth_ok(t.goal, tr.output)[0], (tr.status, tr.edits)
