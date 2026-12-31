"""Plan executor with per-step metadata logging (JSONL) and optional runtime verification.

Each step writes one log record:
  {run_id, ts, step_id, operator, params, inputs: [meta], output: {meta + stats},
   predicted_output: {meta from KG effects}, drift: {attr: [predicted, observed]},
   duration_ms, runtime_violations: [...]}

`drift` compares what the KG predicts (effects) with what the tool actually produced. A
non-empty drift means the KG misdescribes the tool -> a KG maintenance signal (phase-1 QA).
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from . import opa
from .kg import RSPKG
from .tools import TOOLS, Raster, Report, describe

DRIFT_ATTRS = ("type", "bands", "resolution_m", "crs", "scaled", "cloud_masked", "index_name")


def _clean(meta: dict) -> dict:
    return json.loads(json.dumps(meta, default=float))


def _norm(v):
    if isinstance(v, dict):
        return {k: (float(x) if isinstance(x, (int, float)) and x is not None else x) for k, x in v.items()}
    return v


def drift(predicted: dict, observed: dict) -> dict:
    out = {}
    for a in DRIFT_ATTRS:
        p, o = _norm(predicted.get(a)), _norm(observed.get(a))
        if p != o:
            out[a] = [p, o]
    return out


class MetaLogger:
    def __init__(self, log_dir: str | Path, run_id: str | None = None):
        self.run_id = run_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.path = Path(log_dir) / f"run_{self.run_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: dict) -> None:
        record = {"run_id": self.run_id, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=float) + "\n")


def runtime_input(step: dict, inputs: list, result) -> dict:
    out_meta = dict(result.meta)
    out_meta["stats"] = describe(result)
    return {"step": {"id": step["id"], "operator": step["operator"], "params": step.get("params", {})},
            "inputs": [_clean(i.meta) for i in inputs], "output": _clean(out_meta)}


def resampling_sensitivity(plan: dict, step: dict, sources: dict, results: dict, kg: RSPKG) -> float:
    """How much a changed area depends on the interpolation method: |bilinear - nearest| / larger of the two, from a
    second run of the step's lineage. 0 when nothing on the lineage mixes pixel values (KG attribute `resamples`)."""
    attrs = kg.raw.get("negotiation", {}).get("operator_attributes", {})
    mixes = {o for o, a in attrs.items() if a.get("resamples")}
    redo: dict[str, Raster | Report] = {}
    for s in plan["steps"]:
        if s["operator"] in mixes or any(r in redo for r in s["inputs"]):
            ins = [sources[r[4:]] if r.startswith("src:") else redo.get(r, results.get(r)) for r in s["inputs"]]
            extra = {"resampling": "nearest"} if s["operator"] in mixes else {}
            redo[s["id"]] = TOOLS[s["operator"]](*ins, **s.get("params", {}), **extra)
        if s["id"] == step["id"]:
            break
    if step["id"] not in redo:
        return 0.0
    a, b = (r.values["changed_area_m2"] for r in (results[step["id"]], redo[step["id"]]))
    return abs(a - b) / max(a, b) if max(a, b) else 0.0


def rechecked_downstream(v: dict, step_id: str, plan: dict, kg: RSPKG) -> bool:
    """True if a warning on this step is left to the next step: every consumer is an enabler of the condition
    and the KG requires the same condition of that consumer's own output (e.g. a cloudy scene that goes into
    temporal_median_composite: what matters is the NoData left after compositing)."""
    users = [s["operator"] for s in plan["steps"] if step_id in s["inputs"]]
    rechecks = {e["from"] for e in kg.edges if e["type"] == "produces" and v["condition"] in e.get("requires", [])}
    return v["severity"] == "warning" and bool(users) and all(u in v.get("enablers", []) and u in rechecks for u in users)


def execute(plan: dict, sources: dict[str, Raster], kg: RSPKG, logger: MetaLogger | None = None,
            policy_dir: str | Path | None = None, stop_on_error: bool = True) -> dict:
    """Run a plan. Returns {'results': {step_id: obj}, 'violations': [...], 'records': [...]}"""
    results: dict[str, Raster | Report] = {}
    all_violations, records = [], []
    for step in plan["steps"]:
        ins = [sources[r[4:]] if r.startswith("src:") else results[r] for r in step["inputs"]]
        fn = TOOLS[step["operator"]]
        t0 = time.perf_counter()
        res = fn(*ins, **step.get("params", {}))
        dt = (time.perf_counter() - t0) * 1000
        results[step["id"]] = res
        rin = runtime_input(step, ins, res)
        if policy_dir and isinstance(res, Report) and "changed_area_m2" in res.values:
            rin["output"]["stats"]["resampling_sensitivity"] = resampling_sensitivity(plan, step, sources, results, kg)
        predicted = kg.apply_effects(step["operator"], rin["inputs"], step.get("params"))
        viol = opa.runtime_violations(policy_dir, rin) if policy_dir else []
        deferred = [v for v in viol if rechecked_downstream(v, step["id"], plan, kg)]
        viol = [v for v in viol if v not in deferred]
        rec = {"step_id": step["id"], "operator": step["operator"], "params": step.get("params", {}),
               "inputs": rin["inputs"], "output": rin["output"], "predicted_output": _clean(predicted),
               "drift": drift(predicted, rin["output"]), "duration_ms": round(dt, 2),
               "runtime_violations": viol}
        if deferred:
            rec["deferred_warnings"] = deferred
        if isinstance(res, Report):
            rec["report"] = res.values
        records.append(rec)
        if logger:
            logger.write(rec)
        all_violations += viol
        if stop_on_error and any(v["severity"] == "error" for v in viol):
            break
    return {"results": results, "violations": all_violations, "records": records}
