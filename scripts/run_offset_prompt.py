"""LLM plans told the BOA offset field: does the fault "X1 COG values taken as native DN" survive when the LLM sees `boa_offset`?

The LLM planner of run_real_llm.py is not shown `boa_offset`, a metadata field that the static checker reads (C_boa_native).
Here the same prompt carries that one field. Protocol: reports/offset_prompt/protocol.md.

  python scripts/run_offset_prompt.py --count     distinct prompts and calls still needed; calls nothing
  python scripts/run_offset_prompt.py             asks for the missing plans (`claude -p`, no tools, one turn), then runs and scores them
  python scripts/run_offset_prompt.py --report    prints the table from the saved rows

Replies are saved one by one, so an interrupted run resumes. Earlier prompts, replies and results are not touched.
Output: reports/offset_prompt/rows.json, run.json and the replies in reports/llm_cache/offset_prompt_*.jsonl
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
import run_global_llm as GL  # noqa: E402
import run_real_llm as L  # noqa: E402
from rspkg import Compiler, orchestrator as O, realdata as RD  # noqa: E402
from rspkg.llm import CachedLLM, FreePlanner, make_llm  # noqa: E402

EXTRA = ("boa_offset",)
FAULTS = ("L-X1 COG values taken as native DN", "L-C0 clean veg-area")
STORED = ("reports/paper_numbers/real_llm_DG.json", "reports/real_global/llm_rows.json")      # same tasks, field not shown


def load(aoi, cache):
    tasks = GL.load(aoi, cache) if aoi in "HIJK" else L.load(aoi, cache)
    return [t for t in tasks if t.fault in FAULTS]


def prompt_of(kg, t):
    c = L.Capture()
    FreePlanner(kg, c, EXTRA).plan(L.request(t))
    return c.prompt


def stored_rows():
    return [r for f in STORED for r in json.loads((ROOT / f).read_text(encoding="utf-8")) if r["fault"] in FAULTS]


def evaluate(job):
    aoi, scenes, model, sample, table = job
    O.Orchestrator.run = GL.recorded
    kg, rows = GL.graph(), []
    refs = {r["task"]: r["ref_area_m2"] for r in stored_rows() if r.get("ref_area_m2") is not None}
    with tempfile.TemporaryDirectory() as pol:
        Compiler(kg).write(pol)
        for t in load(aoi, scenes):
            base = {"model": model, "sample": sample, "task": t.id, "fault": t.fault, "kind": t.kind}
            empty = {"outcome": "no_plan", "score": None, "ref_area_m2": refs.get(t.id), "final_warnings": []}
            try:
                plan = FreePlanner(kg, L.Replies(table), EXTRA).plan(L.request(t))
            except Exception as exc:
                rows += [{**empty, **base, "config": c, "status": "no_plan", "exception": repr(exc)} for c in L.CONFIGS]
                continue
            for c in L.CONFIGS:
                del GL.TRACES[:]
                try:
                    r = RD.run([replace(t, plan=copy.deepcopy(plan), sources=copy.deepcopy(t.sources))], kg, pol, configs=(c,))[0]
                    r["final_warnings"] = sorted({v["condition"] for v in GL.TRACES[-1].final_warnings})
                except Exception as exc:
                    r = {**empty, "config": c, "status": "crash", "exception": repr(exc)}
                rows.append({**r, **base, "plan": plan})
    return rows


def report(rows):
    tasks = {(r["task"], r["model"], r["sample"]) for r in rows}
    before = [{"final_warnings": [], **r} for r in stored_rows() if (r["task"], r["model"], r["sample"]) in tasks]
    small = lambda r: r["ref_area_m2"] is not None and r["ref_area_m2"] < 1e4  # noqa: E731
    for name, keep in (("headline: reference of at least 1 ha", lambda r: not small(r)), ("reference under 1 ha", small)):
        print("##", name)
        for fault in FAULTS:
            for shown, rs in (("not shown", before), ("shown", rows)):
                for who in ("all", *sorted({r["model"] for r in rs})):
                    for c in L.CONFIGS:
                        n = Counter(G.label(r) for r in rs if keep(r) and r["fault"] == fault and r["config"] == c and who in ("all", r["model"]))
                        if n:
                            print(f"{fault[2:4]}  boa_offset {shown:10}{who:8}{c:10}{sum(n.values()):4}  {dict(n)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=["haiku", "sonnet"])
    ap.add_argument("--samples", nargs="*", type=int, default=[1, 2, 3])
    ap.add_argument("--aois", nargs="*", default=list("DEFGHIJK"))
    ap.add_argument("--cache", default=".cache/s2real", help="scene cache; missing scenes are downloaded")
    ap.add_argument("--replies", default="reports/llm_cache")
    ap.add_argument("--out", default="reports/offset_prompt")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    out = ROOT / a.out
    if a.report:
        return report(json.loads((out / "rows.json").read_text(encoding="utf-8")))
    kg, prompts = GL.graph(), {}
    for aoi in a.aois:
        for t in load(aoi, a.cache):
            prompts.setdefault(prompt_of(kg, t), []).append(t.id)
    caches = {}
    for m in a.models:
        for s in a.samples:
            caches[m, s] = CachedLLM(None, ROOT / a.replies / f"offset_prompt_claude-cli_{m}.jsonl", f"claude-cli:{m}")
            caches[m, s].sample = str(s)
    todo = [(m, s, p) for (m, s), c in caches.items() for p in prompts if c.key(p) not in c.cache]
    n = sum(map(len, prompts.values()))
    print(f"{n} tasks x {len(caches)} model samples = {n * len(caches)} plans; {len(prompts)} distinct prompts; {len(todo)} calls needed", flush=True)
    if a.count:
        return None

    def ask(j):
        llm = make_llm("claude-cli", j[0])
        return j, llm.complete(j[2]), llm.cost_usd or 0, sorted(llm.models_seen)
    out.mkdir(parents=True, exist_ok=True)
    if todo:
        info = out / "run.json"
        log = json.loads(info.read_text(encoding="utf-8")) if info.exists() else []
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
        info.write_text(json.dumps(log, indent=1), encoding="utf-8")
        print(log[-1], flush=True)
        if failed:
            sys.exit(f"{len(failed)} calls failed ({failed[0]}). Nothing was scored; run the same command again to resume.")
    jobs = [(aoi, a.cache, m, s, {p: c.cache[c.key(p)] for p in prompts}) for aoi in a.aois for (m, s), c in caches.items()]
    with ProcessPoolExecutor(a.workers) as ex:
        rows = [r for part in ex.map(evaluate, jobs) for r in part]
    (out / "rows.json").write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    return report(rows)


if __name__ == "__main__":
    main()
