"""KG-grounded planner.

1. Enumerate type-level operator chains from the source type to the goal (RS-PKG paths).
2. Build a *skeleton* plan per chain (branches per acquisition for arity-2 operators).
3. Keep only chains whose skeleton satisfies the goal's `realizes` conditions (checked by
   the same compiled Rego policies used for verification).
4. A Selector picks one chain (heuristic, or an LLM choosing among KG-valid candidates).
5. Complete the skeleton by verify-repair: preprocessing (masking, scaling, resampling,
   reprojection) is inserted by the Repairer from violations -- "planning by repair".
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from . import opa
from .kg import RSPKG
from .repairer import Repairer


@dataclass
class PlanResult:
    plan: dict | None
    candidates: list
    chosen: int | None
    completion_edits: list = field(default_factory=list)
    remaining: list = field(default_factory=list)
    llm_calls: int = 0


class HeuristicSelector:
    """Prefer the shortest chain; ties broken by KG order."""
    name = "heuristic"

    def select(self, task: dict, candidates: list[list[str]]) -> tuple[int, int]:
        return min(range(len(candidates)), key=lambda i: len(candidates[i])), 0


class LLMSelector:
    """Let an LLM pick among KG-valid candidates (it can never invent an off-graph chain)."""
    name = "llm"

    def __init__(self, llm):
        self.llm = llm

    def select(self, task: dict, candidates: list[list[str]]) -> tuple[int, int]:
        prompt = ("You are planning a remote sensing workflow.\n"
                  f"User request: {task.get('query', task['goal'])}\nGoal product: {task['goal']}\n"
                  "Candidate operator chains (all valid in the knowledge graph):\n" +
                  "\n".join(f"{i}: {' -> '.join(c)}" for i, c in enumerate(candidates)) +
                  "\nAnswer with the index of the best chain only.")
        text = self.llm.complete(prompt)
        try:
            idx = int("".join(ch for ch in text if ch.isdigit())[:3] or 0)
        except ValueError:
            idx = 0
        return (idx if 0 <= idx < len(candidates) else 0), 1


class Planner:
    def __init__(self, kg: RSPKG, policy_dir, selector=None, max_completion_rounds: int = 20):
        self.kg = kg
        self.policy_dir = policy_dir
        self.selector = selector or HeuristicSelector()
        self.repairer = Repairer(kg)
        self.max_rounds = max_completion_rounds

    def arity(self, op: str):
        return self.kg.operators[op].get("arity", 1)

    def skeleton(self, chain: list[str], sources: dict, params: dict, goal: str) -> dict:
        """Branch per acquisition up to the first arity-2 operator, then a single line."""
        ordered = sorted(sources, key=lambda n: str(sources[n].get("date")))
        steps, n = [], 0
        join = next((i for i, op in enumerate(chain) if self.arity(op) == 2), None)
        branch_ops = chain[:join] if join is not None else chain
        heads = []
        srcs = ordered[:2] if join is not None else ordered[:1]
        for src in srcs:
            ref = f"src:{src}"
            for op in branch_ops:
                n += 1
                steps.append({"id": f"p{n}", "operator": op, "inputs": [ref]})
                ref = f"p{n}"
            heads.append(ref)
        ref = heads[0]
        if join is not None:
            n += 1
            steps.append({"id": f"p{n}", "operator": chain[join], "inputs": heads})
            ref = f"p{n}"
            for op in chain[join + 1:]:
                n += 1
                steps.append({"id": f"p{n}", "operator": op, "inputs": [ref]})
                ref = f"p{n}"
        for s in steps:
            declared = self.kg.operators[s["operator"]].get("params", {})
            ps = {p: params[p] for p in declared if p in params}
            if ps:
                s["params"] = ps
        return {"goal": goal, "steps": steps}

    def goal_ok(self, plan: dict, sources: dict) -> bool:
        vs = opa.static_violations(self.policy_dir, self.kg.propagate(plan, sources))
        # masking is not part of the skeleton yet: completion sets those parameters (set_effect_param)
        return not any(v["condition"].startswith("G_") and v["repair"]["action"] != "set_effect_param" for v in vs)

    def candidates(self, task: dict) -> list[list[str]]:
        """KG chains whose skeleton meets the goal conditions AND can be completed into a
        verified plan without changing the chain (a completion that has to replace a chain
        operator means the chain was semantically wrong for the goal)."""
        src_type = next(iter(task["sources"].values()))["type"]
        want = self.kg.product_types[task["goal"]].get("change_direction")     # loss goal <-> one-sided operator
        dirs = lambda c: {d for o in c if (d := self.kg.operators[o]["effects"].get("set", {}).get("change_direction"))}
        chains = [c for c in self.kg.type_paths(src_type, task["goal"]) if dirs(c) == ({want} if want else set())]
        keep = []
        for c in chains:
            sk = self.skeleton(c, task["sources"], task.get("params", {}), task["goal"])
            if not self.goal_ok(sk, task["sources"]):
                continue
            _, _, edits, remaining = self.complete(sk, copy.deepcopy(task["sources"]), task.get("catalog"))
            if remaining or any(e["action"] == "replace_producer" for e in edits):
                continue
            keep.append(c)
        return keep

    def complete(self, plan: dict, sources: dict, catalog: dict | None = None):
        edits = []
        for _ in range(self.max_rounds):
            sin = self.kg.propagate(plan, sources)
            vs = [v for v in opa.static_violations(self.policy_dir, sin) if v["severity"] == "error"]
            if not vs:
                return plan, sources, edits, []
            rr = self.repairer.repair(plan, sources, vs, catalog, sin)
            if not rr.changed:
                return plan, sources, edits, vs
            plan, sources = rr.plan, rr.sources
            edits += rr.edits
        sin = self.kg.propagate(plan, sources)
        return plan, sources, edits, opa.static_violations(self.policy_dir, sin)

    def plan(self, task: dict) -> PlanResult:
        cands = self.candidates(task)
        if not cands:
            return PlanResult(None, [], None)
        idx, calls = self.selector.select(task, cands)
        sk = self.skeleton(cands[idx], task["sources"], task.get("params", {}), task["goal"])
        plan, sources, edits, remaining = self.complete(sk, copy.deepcopy(task["sources"]), task.get("catalog"))
        task["sources"] = sources
        return PlanResult(plan, cands, idx, edits, remaining, calls)
