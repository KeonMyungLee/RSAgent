"""LLM plans on real Sentinel-2 windows: the RS-Fault-Real loss tasks, planned by an LLM instead of the expert.

  python scripts/run_real_llm.py --count                      # distinct prompts and missing replies, no calls
  python scripts/run_real_llm.py --models haiku sonnet --samples 1 2 3

The LLM sees what RQ7 shows it (query, source metadata, operator catalog, names of alternative acquisitions). Scoring is
that of RS-Fault-Real: area within 5 % of the loss-only expert plan on the data a correct workflow should use.
Tasks with the same prompt share one reply per sample. Replies are cached; output: reports/real_llm/rows.json
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import run_real as RR  # noqa: E402
from rspkg import RSPKG, Compiler, realdata as RD  # noqa: E402
from rspkg.llm import CachedLLM, FreePlanner, make_llm  # noqa: E402

GOALS = {"VegetationLossArea": 0.2, "VegetationChangeMap": 0.2, "BurnScarMap": 0.2, "WaterMap": 0.0}
QUERY = {"VegetationLossArea": "How many square metres of vegetation were lost between the two acquisitions?",
         "VegetationChangeMap": "Map where vegetation changed between the two acquisitions.",
         "BurnScarMap": "Map the burn scar between the pre- and post-fire acquisitions.",
         "WaterMap": "Map surface water in the first acquisition."}
GOAL = "VegetationLossArea"
CONFIGS = ("no_verify", "full")
PLAN_FAULTS = ("F06", "F07", "F09", "F12")      # injected into the expert plan; with an LLM plan these equal C0
ALL_AOIS = dict(RR.AOIS)


class Capture:
    """Records the prompt instead of answering it."""
    def complete(self, prompt, system=None):
        self.prompt = prompt
        return "{}"


class Replies:
    def __init__(self, table):
        self.table = table

    def complete(self, prompt, system=None):
        return self.table[prompt]


def load(aoi, scenes):
    RR.AOIS = {aoi: ALL_AOIS[aoi]}
    return [t for t in RR.build(Path(scenes)) if t.goal == GOAL and t.fault[2:5] not in PLAN_FAULTS]


def request(t):
    alt = {n: dict(m) for n, m in t.catalog_meta.items()}
    query = QUERY[GOAL] + (" Alternative acquisitions you may use instead: " + ", ".join(f"src:{n}" for n in alt) + "."
                           if alt else "")
    return {"goal": GOAL, "query": query, "sources": {**copy.deepcopy(t.sources), **alt}, "params": {"t": GOALS[GOAL]}}


def prompt_of(kg, t):
    c = Capture()
    FreePlanner(kg, c).plan(request(t))
    return c.prompt


def evaluate(job):
    aoi, scenes, model, sample, table = job
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
    rows = []
    with tempfile.TemporaryDirectory() as pol:
        Compiler(kg).write(pol)
        for t in load(aoi, scenes):
            base = {"model": model, "sample": sample, "task": t.id, "fault": t.fault, "kind": t.kind}
            try:
                plan = FreePlanner(kg, Replies(table)).plan(request(t))
                used = {i[4:] for s in plan["steps"] for i in s.get("inputs", []) if str(i).startswith("src:")}
                srcs = {**copy.deepcopy(t.sources), **{n: copy.deepcopy(m) for n, m in t.catalog_meta.items() if n in used}}
                cat = {n: m for n, m in t.catalog_meta.items() if n not in used}
            except Exception as exc:
                rows += [{**base, "config": c, "status": "no_plan", "outcome": "no_plan", "score": None, "exception": repr(exc)}
                         for c in CONFIGS]
                continue
            for c in CONFIGS:
                try:
                    r = RD.run([replace(t, plan=plan, sources=srcs, catalog_meta=cat)], kg, pol, configs=(c,))[0]
                except Exception as exc:
                    r = {"config": c, "status": "crash", "outcome": "no_plan", "score": None, "exception": repr(exc)}
                rows.append({**r, **base, "plan": plan})
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=["haiku", "sonnet"])
    ap.add_argument("--samples", nargs="*", type=int, default=[1, 2, 3])
    ap.add_argument("--aois", nargs="*", default=["A", "B", "C"])
    ap.add_argument("--cache", default=".cache/s2real", help="scene cache")
    ap.add_argument("--out", default="reports/real_llm")
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
    prompts = {}
    for aoi in a.aois:
        for t in load(aoi, a.cache):
            prompts.setdefault(prompt_of(kg, t), []).append(t.id)
    caches = {(m, s): CachedLLM(None, ROOT / "reports" / "llm_cache" / f"real_llm_claude-cli_{m}.jsonl", f"claude-cli:{m}")
              for m in a.models for s in a.samples}
    todo = []
    for (m, s), c in caches.items():
        c.sample = str(s)
        todo += [(m, s, p) for p in prompts if c.key(p) not in c.cache]
    print(f"{sum(map(len, prompts.values()))} tasks, {len(prompts)} distinct prompts, {len(todo)} calls needed", flush=True)
    if a.count:
        for ids in prompts.values():
            print("  ", ids)
        return

    def ask(j):
        llm = make_llm("claude-cli", j[0])
        return j, llm.complete(j[2]), getattr(llm, "cost_usd", 0) or 0
    cost = 0.0
    with ThreadPoolExecutor(a.workers) as ex:
        for (m, s, p), reply, usd in ex.map(ask, todo):
            caches[m, s].store(p, reply)
            cost += usd
    print(f"{len(todo)} calls, ${cost:.3f}", flush=True)
    jobs = [(aoi, a.cache, m, s, {p: c.cache[c.key(p)] for p in prompts}) for aoi in a.aois for (m, s), c in caches.items()]
    with ProcessPoolExecutor(a.workers) as ex:
        rows = [r for part in ex.map(evaluate, jobs) for r in part]
    out = ROOT / a.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "rows.json").write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    for m in a.models:
        for c in CONFIGS:
            print(m, c, dict(Counter(r["outcome"] for r in rows if r["model"] == m and r["config"] == c)))


if __name__ == "__main__":
    main()
