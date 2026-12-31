"""Run the RS-Fault benchmark across verification/repair configurations.

  python scripts/run_rsfault.py [--seeds 1 2 3] [--policies policies|policies_dd]
Outputs reports/rsfault_results.json and reports/rsfault_results.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rspkg import RSPKG, Compiler, opa  # noqa: E402
from rspkg import rsfault as RF  # noqa: E402

CONFIG_LABEL = {"no_verify": "no checks", "static_only": "static only", "runtime_only": "runtime only",
             "detect_both": "static + runtime", "full": "full (checks and repair)", "full_no_warn": "full, warnings not repaired"}


def a_variant(args) -> str:
    return args.variant


def bootstrap(rows, n_boot: int = 2000, seed: int = 0) -> dict:
    """95% CI of outcome rates, resampling faulty tasks with replacement (clustered by task)."""
    import numpy as np
    rng = np.random.default_rng(seed)
    out = {}
    for c in {r["config"] for r in rows}:
        rs = [r for r in rows if r["config"] == c and r["kind"] != "clean"]
        n = len(rs)
        res = {}
        for key in ("correct", "silent_error"):
            x = np.array([r["outcome"] == key for r in rs], float)
            bs = [x[rng.integers(0, n, n)].mean() for _ in range(n_boot)]
            res[key] = (float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5)))
        out[c] = res
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", nargs="*", type=int, default=[1, 2, 3, 4, 5])
    ap.add_argument("--configs", nargs="*", default=list(CONFIG_LABEL))
    ap.add_argument("--variant", choices=["compiled", "dd"], default="compiled")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
    if a_variant(args) == "dd":
        pol = ROOT / "policies_dd"
        Compiler(kg).write_data_driven(pol)
    else:
        pol = ROOT / "policies"
        Compiler(kg).write(pol)
    opa.check(pol)
    t0 = time.time()
    tasks = RF.build_tasks(seeds=tuple(args.seeds))
    rows = RF.run(tasks, configs=tuple(args.configs), kg=kg, policy_dir=pol)
    summ = RF.summarize(rows)
    ci = bootstrap(rows)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    tag = args.tag or ("" if args.variant == "compiled" else "_dd")
    (out / f"rsfault_results{tag}.json").write_text(json.dumps({"summary": summ, "ci95": ci, "rows": rows}, indent=1,
                                                               default=str), encoding="utf-8")
    pct = lambda x: f"{100 * x:.0f}%"
    n_types = len({t.fault for t in tasks})
    md = [f"# RS-Fault results ({len(tasks)} tasks = {n_types} types x {len(args.seeds)} seeds, {len(rows)} runs, "
          f"{time.time() - t0:.0f} s)", "",
          f"Policy variant: {args.variant}", "",
          "| configuration | correct [95% CI] | silent error [95% CI] | stopped | wrong after repair | clean tasks correct | false alarms | mean edits |",
          "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for c, s in summ.items():
        lo_c, hi_c = ci[c]["correct"]
        lo_s, hi_s = ci[c]["silent_error"]
        md.append(f"| {CONFIG_LABEL[c]} | {pct(s['correct'])} [{pct(lo_c)}–{pct(hi_c)}] | {pct(s['silent_error'])} [{pct(lo_s)}–{pct(hi_s)}] | {pct(s['detected'])} | "
                  f"{pct(s['wrong_after_repair'])} | {pct(s['clean_correct'])} | {pct(s['false_alarm'])} | "
                  f"{s['mean_edits']:.1f} |")
    md += ["", "Shares of the faulty tasks; clean tasks correct and false alarms are shares of the clean tasks.", "",
           "## Results by fault type (all seeds)", "",
           "| fault | " + " | ".join(CONFIG_LABEL[c] for c in args.configs) + " |",
           "| --- |" + " --- |" * len(args.configs)]
    short = {"correct": "correct", "silent_error": "silent error", "detected": "stopped", "wrong_after_repair": "wrong after repair"}
    by = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by[r["fault"]][r["config"]].append(r["outcome"])
    for f in sorted(by):
        cells = []
        for c in args.configs:
            outs = by[f][c]
            maj = max(set(outs), key=outs.count)
            cells.append(short[maj] + ("" if outs.count(maj) == len(outs) else f" ({outs.count(maj)}/{len(outs)})"))
        md.append(f"| {f} | " + " | ".join(cells) + " |")
    (out / f"rsfault_results{tag}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
