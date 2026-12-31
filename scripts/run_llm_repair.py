"""LLM repair of runtime and two-fault tasks, by what the violation tells the LLM: reports/llm_repair/protocol.md.

Run on a computer where `claude` is installed and logged in (every call is `claude -p`, no tools, one turn):

  python scripts/run_llm_repair.py --count      tasks and runs; calls nothing
  python scripts/run_llm_repair.py              runs everything; a second run resumes from the saved replies
  python scripts/run_llm_repair.py --report     prints the table from the saved rows

Output: reports/llm_repair/rows.json, run.json (models, dates, cost) and the replies in reports/llm_cache/llm_repair_*.jsonl.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rspkg import RSPKG, Compiler  # noqa: E402
from rspkg import compound as CF  # noqa: E402
from rspkg import rsfault as RF  # noqa: E402
from rspkg.llm import (PLAN_FORMAT, CachedLLM, extract_json, make_llm, operator_catalog, source_brief)  # noqa: E402
from rspkg.orchestrator import CONFIGS, Config, Orchestrator, violations_to_text  # noqa: E402
from rspkg.repairer import RepairResult  # noqa: E402

OUT = ROOT / "reports" / "llm_repair"
ARMS = ("full", "name", "none")
LOCK = threading.Lock()


class Cache(CachedLLM):
    def store(self, prompt, reply, system=None):
        with LOCK:
            super().store(prompt, reply, system)


def feedback(arm, vs):
    if arm == "none":
        return "A check failed."
    if arm == "name":
        return violations_to_text(vs)
    return "\n".join(json.dumps(v, default=str, sort_keys=True) for v in vs)


class LLMRepairer:
    """The repair prompt of rspkg.llm.StringFeedbackRepairer; only the text under `Errors:` differs between arms."""

    def __init__(self, kg, llm, arm):
        self.kg, self.llm, self.arm, self.calls = kg, llm, arm, 0

    def repair(self, plan, sources, violations, catalog=None, static_input=None):
        prompt = (f"The following plan failed verification:\n{json.dumps(plan)}\nErrors:\n{feedback(self.arm, violations)}\n"
                  f"Sources: {source_brief(sources)}\nAlternative acquisitions: {source_brief(catalog or {})}\n"
                  f"Operators:\n{operator_catalog(self.kg)}\nFix the plan. " + PLAN_FORMAT)
        self.calls += 1
        try:
            new = extract_json(self.llm.complete(prompt))
        except (ValueError, json.JSONDecodeError):
            return RepairResult(plan=copy.deepcopy(plan), sources=copy.deepcopy(sources))
        srcs = copy.deepcopy(sources)
        for s in new.get("steps", []):
            for r in s.get("inputs", []):
                if r.startswith("src:") and r[4:] not in srcs and r[4:] in (catalog or {}):
                    srcs[r[4:]] = copy.deepcopy(catalog[r[4:]])
        return RepairResult(plan=new, sources=srcs, edits=[{"action": "llm_rewrite"}] if new.get("steps") != plan.get("steps") else [])


def tasks():
    return [t for t in RF.build_tasks(seeds=(1,)) if t.kind == "runtime"] + CF.build(k_values=(2,), seeds=(1,))


def group(t):
    return "runtime" if t.kind == "runtime" else "two faults"


def score(t, tr):
    ok, s = RF.truth_ok(t.plan["goal"], tr.output, t.truth_area)      # the goal asked for, not the one the reply claims
    if tr.status != "success":
        o = "stopped"
    else:
        o = "correct" if ok else ("wrong, warning" if tr.final_warnings else "wrong, no signal")
    return {"outcome": o, "score": s, "status": tr.status, "exception": tr.exception, "plan": tr.plan,
            "warnings": sorted({v["condition"] for v in tr.final_warnings})}


def one(t, kg, pol, model, arm, llm):
    base = {"task": t.id, "fault": t.fault, "group": group(t), "model": model, "arm": arm}
    rep = LLMRepairer(kg, llm, arm) if llm else None
    cfg = Config(arm, external_repairer=rep) if llm else CONFIGS["full"]
    try:
        tr = Orchestrator(kg, pol).run(copy.deepcopy(t.plan), copy.deepcopy(t.sources), t.rasters, copy.deepcopy(t.catalog_meta), cfg)
        r = score(t, tr)
    except RuntimeError:                     # the call itself failed: not a result, run again to resume
        raise
    except Exception as exc:                 # the reply is no usable plan (unknown operator, missing input ...)
        r = {"outcome": "stopped", "score": None, "status": "unusable plan", "exception": f"{type(exc).__name__}: {exc}"[:200], "warnings": []}
    return {**base, **r, "llm_calls": rep.calls if rep else 0}


def report(rows):
    print("| repairer | feedback | group | n | correct | wrong, no signal | wrong, warning | stopped | calls per task |\n|---|---|---|---|---|---|---|---|---|")
    for m, a in sorted({(r["model"], r["arm"]) for r in rows}):
        for g in ("runtime", "two faults"):
            z = [r for r in rows if (r["model"], r["arm"], r["group"]) == (m, a, g)]
            c = Counter(r["outcome"] for r in z)
            print(f"| {m} | {a} | {g} | {len(z)} | " + " | ".join(str(c[o]) for o in ("correct", "wrong, no signal", "wrong, warning", "stopped"))
                  + f" | {sum(r['llm_calls'] for r in z) / max(1, len(z)):.1f} |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=["haiku", "sonnet"])
    ap.add_argument("--arms", nargs="*", default=list(ARMS), choices=ARMS)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--replies", default="reports/llm_cache")
    ap.add_argument("--out", default="reports/llm_repair")
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    out = ROOT / a.out
    if a.report:
        return report(json.loads((out / "rows.json").read_text(encoding="utf-8")))
    ts = tasks()
    print(f"{len(ts)} tasks {dict(Counter(map(group, ts)))} x {len(a.models)} models x {len(a.arms)} feedback texts = "
          f"{len(ts) * len(a.models) * len(a.arms)} runs, each with one or more calls", flush=True)
    if a.count:
        return None
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
    llms = {m: Cache(make_llm("claude-cli", m), ROOT / a.replies / f"llm_repair_claude-cli_{m}.jsonl", f"claude-cli:{m}") for m in a.models}
    rows, failed = [], []
    with tempfile.TemporaryDirectory() as pol, ThreadPoolExecutor(a.workers) as ex:
        Compiler(kg).write(pol)
        jobs = [ex.submit(one, t, kg, pol, "graph", "repair", None) for t in ts]
        jobs += [ex.submit(one, t, kg, pol, m, arm, llms[m]) for m in a.models for arm in a.arms for t in ts]
        for i, f in enumerate(as_completed(jobs), 1):
            try:
                rows.append(f.result())
            except RuntimeError as exc:
                failed.append(str(exc)[:200])
            if i % 20 == 0:
                print(f"  {i}/{len(jobs)}", flush=True)
    out.mkdir(parents=True, exist_ok=True)
    info = out / "run.json"
    log = json.loads(info.read_text(encoding="utf-8")) if info.exists() else []
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    log.append({"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "commit": head, "failed_runs": len(failed),
                "calls": {m: x.calls for m, x in llms.items()}, "cost_usd_estimate": round(sum(x.cost_usd or 0 for x in llms.values()), 3),
                "models": {m: sorted(x.models_seen) for m, x in llms.items()}})
    info.write_text(json.dumps(log, indent=1), encoding="utf-8")
    print(log[-1], flush=True)
    if failed:
        sys.exit(f"{len(failed)} runs failed on a call ({failed[0]}). No rows were written; run the same command again to resume.")
    rows.sort(key=lambda r: (r["model"], r["arm"], r["group"], r["task"]))
    (out / "rows.json").write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    return report(rows)


if __name__ == "__main__":
    main()
