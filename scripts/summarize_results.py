"""Recount the numbers in the abstract from the stored rows. Needs only Python: no OPA, no scenes, no LLM.

  python scripts/summarize_results.py [--check]     # --check fails if a count differs from the abstract
"""
import argparse
import json
from collections import Counter
from pathlib import Path

REPORTS = Path(__file__).resolve().parent.parent / "reports"


def load(path):
    return json.loads((REPORTS / path).read_text(encoding="utf-8"))


def outcome(r):
    """correct, stopped, or wrong."""
    return "stopped" if r["status"] != "success" else "correct" if r["outcome"] == "correct" else "wrong"


def scored(r):
    """Area references under 1 ha are left out; map tasks have no area and are kept."""
    return r["ref_area_m2"] is None or r["ref_area_m2"] >= 1e4


def held_out(rows, config, skip=None):
    rows = [r for r in rows if r["kind"] != "clean" and r["config"] == config and scored(r) and not (skip and skip in r["fault"])]
    n = Counter(map(outcome, rows))
    return {"n": len(rows), "correct": n["correct"], "stopped": n["stopped"], "wrong": n["wrong"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    got = {}
    author = load("real_holdout/expert_rows_final_graph.json") + load("real_global/expert_rows.json")
    llm = load("paper_numbers/real_llm_DG.json") + load("real_global/llm_rows.json")
    print("Held-out Sentinel-2 windows D-K, faulty runs with a reference of at least 1 ha")
    for who, rows, skip in (("author plans", author, None), ("LLM plans", llm, "X1")):
        for config, label in (("no_verify", "no checks"), ("full", "full checks")):
            got[who, label] = held_out(rows, config, skip)
            print(f"  {who:13}{label:12}", got[who, label])
    print("  LLM plans leave out fault X1, which the prompt did not reveal; with it:",
          held_out(llm, "no_verify"), held_out(llm, "full"))

    print("Repair of 41 synthetic tasks, correct answers")
    repair = Counter((r["model"], r["arm"]) for r in load("llm_repair/rows.json") if r["outcome"] == "correct")
    for (model, arm), n in sorted(repair.items()):
        print(f"  {model:8}{arm:8}{n}")
    got["repair"] = [repair["graph", "repair"], repair["haiku", "none"], repair["haiku", "name"], repair["sonnet", "none"], repair["sonnet", "name"]]

    rows = [r for r in load("offset_prompt/rows.json") if "C0" in r["fault"] and r["model"] == "haiku" and r["config"] == "full" and scored(r)]
    got["missing condition"] = [sum(outcome(r) == "wrong" and not r["final_warnings"] for r in rows), len(rows)]
    print("Missing condition (Haiku, no fault, offset field shown): wrong with every check passed {} of {}".format(*got["missing condition"]))

    rows = load("paper_numbers/unseen_frozen.json")
    silent = {r["fault"] for r in rows if r["config"] == "no_verify" and r["outcome"] == "silent_error"}
    fixed = {f for f in silent if all(r["outcome"] == "correct" for r in rows if r["fault"] == f and r["config"] == "full")}
    got["unseen"] = [len(fixed), len(silent)]
    print("Silent fault types written after the graph was first frozen: repaired {} of {}".format(*got["unseen"]))

    if a.check:
        want = {("author plans", "no checks"): {"n": 195, "correct": 8, "stopped": 15, "wrong": 172},
                ("author plans", "full checks"): {"n": 195, "correct": 177, "stopped": 18, "wrong": 0},
                ("LLM plans", "no checks"): {"n": 282, "correct": 162, "stopped": 18, "wrong": 102},
                ("LLM plans", "full checks"): {"n": 282, "correct": 268, "stopped": 8, "wrong": 6},
                "repair": [35, 12, 28, 6, 35], "missing condition": [14, 18], "unseen": [2, 5]}
        bad = {k: (got[k], v) for k, v in want.items() if got[k] != v}
        assert not bad, bad
        print("all counts match the abstract")


if __name__ == "__main__":
    main()
