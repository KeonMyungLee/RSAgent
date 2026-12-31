"""LLM plans on the held-out windows outside Korea (H-K): amendment 1 of reports/real_global/protocol.md.

Run on a computer where `claude` is installed and logged in (every call is `claude -p`, no tools, one turn):

  python scripts/run_global_llm.py --count     distinct prompts and calls still needed; calls nothing
  python scripts/run_global_llm.py             asks for the missing plans, then runs and scores them
  python scripts/run_global_llm.py --report    prints the table from the saved rows

Prompt, planner and scoring are those of run_real_llm.py. Replies are saved one by one, so an interrupted run resumes.
Output: reports/real_global/llm_rows.json, llm_run.json (models, dates, cost) and the replies in reports/llm_cache/.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import run_global as G  # noqa: E402
import run_real_llm as L  # noqa: E402
from rspkg import RSPKG, Compiler, orchestrator as O, realdata as RD  # noqa: E402
from rspkg.llm import CachedLLM, FreePlanner, make_llm  # noqa: E402

RUN = O.Orchestrator.run
TRACES = []


def recorded(self, *x, **k):
    TRACES.append(RUN(self, *x, **k))
    return TRACES[-1]


def load(aoi, cache):
    w = json.loads((G.OUT / "windows.json").read_text(encoding="utf-8"))[aoi]
    return [t for t in G.build(aoi, w, cache) if t.goal == L.GOAL and t.fault[2:5] not in L.PLAN_FAULTS]


def graph():
    return RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)


def evaluate(job):
    aoi, scenes, model, sample, table = job
    O.Orchestrator.run = recorded
    kg, rows = graph(), []
    refs = {r["task"]: r["ref_area_m2"] for r in json.loads((G.OUT / "expert_rows.json").read_text(encoding="utf-8"))}
    with tempfile.TemporaryDirectory() as pol:
        Compiler(kg).write(pol)
        for t in load(aoi, scenes):
            base = {"model": model, "sample": sample, "task": t.id, "fault": t.fault, "kind": t.kind}
            empty = {"outcome": "no_plan", "score": None, "ref_area_m2": refs.get(t.id), "final_warnings": []}
            try:
                plan = FreePlanner(kg, L.Replies(table)).plan(L.request(t))
                used = {i[4:] for s in plan["steps"] for i in s.get("inputs", []) if str(i).startswith("src:")}
                srcs = {**copy.deepcopy(t.sources), **{n: copy.deepcopy(m) for n, m in t.catalog_meta.items() if n in used}}
                cat = {n: m for n, m in t.catalog_meta.items() if n not in used}
            except Exception as exc:
                rows += [{**empty, **base, "config": c, "status": "no_plan", "exception": repr(exc)} for c in L.CONFIGS]
                continue
            for c in L.CONFIGS:
                del TRACES[:]
                try:
                    r = RD.run([replace(t, plan=copy.deepcopy(plan), sources=srcs, catalog_meta=cat)], kg, pol, configs=(c,))[0]
                    r["final_warnings"] = sorted({v["condition"] for v in TRACES[-1].final_warnings})
                except Exception as exc:
                    r = {**empty, "config": c, "status": "crash", "exception": repr(exc)}
                rows.append({**r, **base, "plan": plan})
    return rows


def report(rows):
    small = lambda r: r["ref_area_m2"] is not None and r["ref_area_m2"] < 1e4  # noqa: E731
    for name, keep in (("headline: reference of at least 1 ha", lambda r: not small(r)), ("reference under 1 ha", small)):
        print("##", name)
        for kind in ("faulty", "clean"):
            for who in ("all", *sorted({r["model"] for r in rows})):
                for c in L.CONFIGS:
                    n = Counter(G.label(r) for r in rows if keep(r) and r["config"] == c and (r["kind"] == "clean") == (kind == "clean")
                                and who in ("all", r["model"]))
                    if n:
                        print(f"{kind:7}{who:8}{c:10}{sum(n.values()):4}  {dict(n)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=["haiku", "sonnet"])
    ap.add_argument("--samples", nargs="*", type=int, default=[1, 2, 3])
    ap.add_argument("--aois", nargs="*", default=list("HIJK"))
    ap.add_argument("--cache", default=".cache/s2real", help="scene cache; missing scenes are downloaded")
    ap.add_argument("--replies", default="reports/llm_cache")
    ap.add_argument("--out", default="reports/real_global")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    out = ROOT / a.out
    if a.report:
        return report(json.loads((out / "llm_rows.json").read_text(encoding="utf-8")))
    kg, prompts = graph(), {}
    for aoi in a.aois:
        for t in load(aoi, a.cache):
            prompts.setdefault(L.prompt_of(kg, t), []).append(t.id)
    caches = {}
    for m in a.models:
        for s in a.samples:
            caches[m, s] = CachedLLM(None, ROOT / a.replies / f"real_global_claude-cli_{m}.jsonl", f"claude-cli:{m}")
            caches[m, s].sample = str(s)
    todo = [(m, s, p) for (m, s), c in caches.items() for p in prompts if c.key(p) not in c.cache]
    n = sum(map(len, prompts.values()))
    print(f"{n} tasks x {len(caches)} model samples = {n * len(caches)} plans; {len(prompts)} distinct prompts; {len(todo)} calls needed", flush=True)
    if a.count:
        return None

    info = out / "llm_run.json"
    log = json.loads(info.read_text(encoding="utf-8")) if info.exists() else []

    def ask(j):
        llm = make_llm("claude-cli", j[0])
        return j, llm.complete(j[2]), llm.cost_usd or 0, sorted(llm.models_seen)
    if todo:
        cost, seen, failed = 0.0, {}, []
        with ThreadPoolExecutor(a.workers) as ex:
            for i, f in enumerate(as_completed([ex.submit(ask, j) for j in todo]), 1):
                try:
                    (m, s, p), reply, usd, ids = f.result()
                except Exception as exc:
                    failed.append(str(exc)[:200])
                    continue
                caches[m, s].store(p, reply)
                cost += usd
                seen.setdefault(m, set()).update(ids)
                if i % 10 == 0:
                    print(f"  {i}/{len(todo)}", flush=True)
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        log.append({"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "commit": head, "calls": len(todo) - len(failed),
                    "failed": len(failed), "cost_usd_estimate": round(cost, 3), "models": {m: sorted(x) for m, x in seen.items()}})
        out.mkdir(parents=True, exist_ok=True)
        info.write_text(json.dumps(log, indent=1), encoding="utf-8")
        print(log[-1], flush=True)
        if failed:
            sys.exit(f"{len(failed)} calls failed ({failed[0]}). Nothing was scored; run the same command again to resume.")
    jobs = [(aoi, a.cache, m, s, {p: c.cache[c.key(p)] for p in prompts}) for aoi in a.aois for (m, s), c in caches.items()]
    with ProcessPoolExecutor(a.workers) as ex:
        rows = [r for part in ex.map(evaluate, jobs) for r in part]
    out.mkdir(parents=True, exist_ok=True)
    (out / "llm_rows.json").write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    return report(rows)


if __name__ == "__main__":
    main()
