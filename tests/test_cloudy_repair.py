"""Cloudy scene: a clear alternative replaces it; compositing is the fallback when the alternatives are cloudy too."""
import pytest

from rspkg import plans as P, rsfault as RF
from rspkg.orchestrator import CONFIGS, Orchestrator
from rspkg.synth import make_scene, static_meta


def _run(kg, policies, alts, t2_cloud=0.6):
    r = {"t1": make_scene("2026-05-01", seed=1), "t2": make_scene("2026-08-01", veg_loss=True, cloud_frac=t2_cloud, seed=101)}
    cat = {}
    for i, (name, (date, cloud)) in enumerate(alts.items()):
        r[name] = make_scene(date, veg_loss=True, cloud_frac=cloud, seed=20 + i)
        cat[name] = dict(static_meta(r[name]), slot="t2")
    return Orchestrator(kg, policies).run(P.veg_loss_area(), {k: static_meta(r[k]) for k in ("t1", "t2")}, r, cat, CONFIGS["full"])


def _scenes(tr):
    return {i[4:] for s in tr.plan["steps"] for i in s["inputs"] if i.startswith("src:")}


def test_nearest_clear_alternative_replaces_the_scene(kg, policies):
    tr = _run(kg, policies, {"far": ("2026-08-20", 0.0), "near": ("2026-08-06", 0.0)})
    assert _scenes(tr) == {"t1", "near"} and [e["mode"] for e in tr.edits] == ["replace"]
    assert RF.truth_ok("VegetationLossArea", tr.output)[0]


def test_second_alternative_is_tried_when_the_first_is_cloudy(kg, policies):
    tr = _run(kg, policies, {"near": ("2026-08-06", 0.7), "far": ("2026-08-20", 0.0)})
    assert _scenes(tr) == {"t1", "far"} and RF.truth_ok("VegetationLossArea", tr.output)[0]


@pytest.mark.parametrize("n", [1, 3])
def test_composite_of_all_scenes_when_alternatives_are_cloudy(kg, policies, n):
    tr = _run(kg, policies, {f"a{i}": (f"2026-08-{6 + i:02d}", 0.6) for i in range(n)})
    assert tr.status == "success"
    assert _scenes(tr) == {"t1", "t2", *(f"a{i}" for i in range(n))}
    assert sum(s["operator"] == "temporal_median_composite" for s in tr.plan["steps"]) == 1


def test_no_alternative_leaves_the_plan_alone(kg, policies):
    tr = _run(kg, policies, {})
    assert tr.edits == [] and _scenes(tr) == {"t1", "t2"}
