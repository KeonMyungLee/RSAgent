import copy

import pytest

from rspkg import RSPKG, KGValidationError
from conftest import ROOT

KG_PATH = ROOT / "kg" / "sentinel2_optical.yaml"


def test_kg_valid_and_all_conditions_attached(kg):
    assert kg.validate(check_tools=True) == []


def test_every_product_reachable(kg):
    assert kg.unreachable_products() == []
    assert ["compute_ndvi", "raster_difference", "threshold_change"] in kg.type_paths("S2_L2A_stack", "VegetationChangeMap")


@pytest.mark.parametrize("cond, expected", [
    ("C_scaled", ["scale_reflectance"]),
    ("C_not_scaled", []),
    ("C_cloud_masked", ["mask_clouds_scl"]),
    ("C_res_nbr", ["resample_to_10m"]),
    ("C_same_crs", ["align_to_reference", "reproject"]),
    ("C_projected_crs", ["reproject"]),
    ("P_mask_before_index", ["mask_clouds_scl"]),
    ("C_masked_nodata", ["temporal_median_composite"]),
    ("C_same_grid", ["align_to_reference"]),
])
def test_enablers_are_derived_from_effects(kg, cond, expected):
    assert kg.enablers(cond) == expected


def _mutated(fn):
    kg = RSPKG.load(KG_PATH, validate=False)
    raw = copy.deepcopy(kg.raw)
    fn(raw)
    return raw


@pytest.mark.parametrize("mutation, needle", [
    (lambda r: r["conditions"][0].update(template="nonsense"), "schema"),
    (lambda r: r["edges"].append({"from": "compute_ndvi", "to": "S2_L2A_stack", "type": "consumes", "requires": ["C_missing"]}), "unknown condition"),
    (lambda r: r["edges"].append({"from": "S2_L2A_stack", "to": "compute_ndvi", "type": "consumes"}), "must be a operator"),
    (lambda r: r["edges"].append({"from": "compute_ndvi", "to": "IndexRaster", "type": "produces", "requires": ["C_scaled"]}), "expected post"),
    (lambda r: r["operators"].append({"id": "orphan", "tool_ref": "x.y", "description": "d", "effects": {}}), "no consumes edge"),
])
def test_validator_rejects_broken_graphs(tmp_path, mutation, needle):
    import yaml
    raw = _mutated(mutation)
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(KGValidationError) as exc:
        RSPKG.load(p)
    assert any(needle in m for m in exc.value.problems), exc.value.problems
