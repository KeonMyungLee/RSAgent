"""Demo: fault matrix + silent-error impact.

  python demo/run_demo.py            -> prints tables, writes demo/fault_matrix.md and logs/*.jsonl
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from rasterio.crs import CRS  # noqa: E402

from rspkg import RSPKG, Compiler, opa  # noqa: E402
from rspkg import plans as P  # noqa: E402
from rspkg.executor import MetaLogger, execute  # noqa: E402
from rspkg.synth import make_scene, shift_grid, static_meta  # noqa: E402
from test_static_faults import FAULTS, src  # noqa: E402

TRUE_M2 = 25_600.0


def main() -> None:
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
    pol = ROOT / "policies"
    Compiler(kg).write(pol)
    opa.check(pol)
    md = ["# RS-PKG demo", "",
          f"KG: {len(kg.operators)} operators, {len(kg.conditions)} conditions, {len(kg.edges)} edges", ""]

    # ---------------------------------------------------------------- static
    md += ["## Injected static faults (found before execution)", "",
           "| fault | violated condition | step | repair hint from the graph |", "| --- | --- | --- | --- |"]
    for name, (plan, kw, _) in FAULTS.items():
        vs = opa.static_violations(pol, kg.propagate(plan, src(**kw)))
        conds = ", ".join(sorted({v["condition"] for v in vs})) or "—"
        nodes = ", ".join(sorted({v["node"] for v in vs})) or "—"
        hint = vs[0]["hint"] if vs else "—"
        md.append(f"| {name} | {conds} | {nodes} | {hint} |")
    print("\n".join(md[-(len(FAULTS) + 2):]))

    # ----------------------------------------------------- silent-error impact
    base = lambda **kw: {"t1": make_scene("2026-05-01", seed=1, **kw.get("t1", {})),
                         "t2": make_scene("2026-08-01", veg_loss=True, seed=2, **kw.get("t2", {}))}
    shifted = base()
    shifted["t2"] = shift_grid(shifted["t2"], 20.0)
    cloudy = base(t2=dict(cloud_frac=0.6))
    cases = [
        ("no fault", P.veg_change_area(), base()),
        ("R1 input already scaled", P.veg_change_area(), base(t1=dict(already_scaled=True))),
        ("R3 grid offset of 20 m (same CRS)", P.veg_change_area(), shifted),
        ("F04 no cloud mask (60% cloud)", P.drop_step(P.veg_change_area(), "s4", "src:t2"), cloudy),
        ("F07 area computed in a geographic CRS", _reproject_both_exec(), base()),
    ]
    md += ["", "## Effect of silent errors (without and with checks)", "",
           f"True vegetation loss: {TRUE_M2:,.0f} m² (16×16 pixels × 100 m²)", "",
           "| case | area without checks | error | with checks |", "| --- | --- | --- | --- |"]
    for label, plan, sc in cases:
        raw = execute(plan, sc, kg, policy_dir=None, stop_on_error=False)
        area = raw["records"][-1].get("report", {}).get("changed_area_m2")
        err = "—" if area is None else f"{(area - TRUE_M2) / TRUE_M2:+.0%}"
        sv = opa.static_violations(pol, kg.propagate(plan, {k: static_meta(v) for k, v in sc.items()}))
        if sv:
            verdict = "blocked before execution: " + ", ".join(sorted({v["condition"] for v in sv}))
        else:
            ver = execute(plan, sc, kg, MetaLogger(ROOT / "logs"), pol)
            vs = ver["violations"]
            verdict = ("found at run time: " + ", ".join(f"{v['condition']}@{v['node']}" for v in vs)) if vs else "passed"
        # zonal_change_area works in CRS units, so a geographic CRS gives square degrees, not m²
        crs = raw["records"][-1]["output"].get("crs")
        unit = "deg²" if crs and CRS.from_string(crs).is_geographic else "m²"
        area_s = "—" if area is None else f"{area:,.4g} {unit}" if area < 1 else f"{area:,.0f} {unit}"
        md.append(f"| {label} | {area_s} | {err} | {verdict} |")
    print("\n".join(md[-(len(cases) + 2):]))
    (ROOT / "demo" / "fault_matrix.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n-> demo/fault_matrix.md")


def _reproject_both_exec():
    from test_static_faults import _reproject_both
    return _reproject_both(P.veg_change_area(), "EPSG:4326")


if __name__ == "__main__":
    main()
