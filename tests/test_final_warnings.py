"""final_warnings holds the warnings of the returned answer; warnings also holds those of plans that repair discarded."""
import copy

import pytest

from rspkg import orchestrator as O
from rspkg import rsfault as RF

CLOUDY = ["C_index_nodata", "C_masked_nodata"]


@pytest.fixture(scope="module")
def cloudy():
    return next(t for t in RF.build_tasks(seeds=(1,)) if t.fault.startswith("R2"))


def _run(kg, policies, task, config, catalog):
    return O.Orchestrator(kg, policies).run(copy.deepcopy(task.plan), copy.deepcopy(task.sources), task.rasters,
                                            copy.deepcopy(catalog), O.CONFIGS[config])


def _names(violations):
    return sorted(v["condition"] for v in violations)


def test_warnings_of_a_replaced_scene_do_not_attach_to_the_answer(kg, policies, cloudy):
    tr = _run(kg, policies, cloudy, "full", cloudy.catalog_meta)
    assert tr.status == "success" and tr.executions == 2
    assert [e["action"] for e in tr.edits] == ["use_alternative"]
    assert _names(tr.warnings) == CLOUDY
    assert tr.final_warnings == []


@pytest.mark.parametrize("config, has_alternative", [("full", False), ("full_no_warn", True), ("detect_both", True)])
def test_warnings_stay_when_the_cloudy_scene_is_kept(kg, policies, cloudy, config, has_alternative):
    tr = _run(kg, policies, cloudy, config, cloudy.catalog_meta if has_alternative else {})
    assert tr.status == "success" and tr.output is not None and tr.edits == []
    assert _names(tr.final_warnings) == CLOUDY


def test_a_stopped_run_has_no_final_warnings(kg, policies, cloudy, monkeypatch):
    found = [{"condition": "C_masked_nodata", "node": "s4", "severity": "warning"},
             {"condition": "C_index_range", "node": "s6", "severity": "error"}]
    monkeypatch.setattr(O, "execute", lambda *a, **k: {"violations": found, "results": {}, "records": []})
    tr = _run(kg, policies, cloudy, "detect_both", {})
    assert tr.status == "blocked_runtime" and tr.output is None
    assert _names(tr.warnings) == ["C_masked_nodata"] and tr.final_warnings == []
