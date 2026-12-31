import json

from rspkg import Compiler


def test_manifest_covers_attached_conditions(kg, policies):
    manifest = json.loads((policies / "_manifest.json").read_text())
    compiled = set(manifest["static_conditions"]) | set(manifest["runtime_conditions"])
    attached = {c for e in kg.edges for c in e.get("requires", [])}
    assert compiled == attached


def test_phase_split(kg, policies):
    manifest = json.loads((policies / "_manifest.json").read_text())
    for cid in manifest["static_conditions"]:
        assert kg.conditions[cid]["phase"] == "static"
    for cid in manifest["runtime_conditions"]:
        assert kg.conditions[cid]["phase"] == "runtime"


def test_reviewed_only_build_excludes_drafts(kg):
    files = Compiler(kg, include_status=("reviewed",)).build()
    assert json.loads(files["_manifest.json"])["static_conditions"] == []
    assert "deny contains" in files["static.rego"]  # only the auto-derived type rule remains


def test_hints_come_from_kg(kg):
    meta = Compiler(kg).cond_meta("C_res_nbr", ["compute_nbr"])
    assert meta["enablers"] == ["resample_to_10m"]
    assert meta["hint"] == "insert resample_to_10m before compute_nbr"
