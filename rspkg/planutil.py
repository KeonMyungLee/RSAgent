"""Plan manipulation helpers shared by the planner and the repairer."""
from __future__ import annotations

import copy
import itertools

_counter = itertools.count(1)


def new_id(plan: dict, prefix: str = "r") -> str:
    used = {s["id"] for s in plan["steps"]}
    while True:
        cand = f"{prefix}{next(_counter)}"
        if cand not in used:
            return cand


def step(plan: dict, sid: str) -> dict:
    return next(s for s in plan["steps"] if s["id"] == sid)


def index_of(plan: dict, sid: str) -> int:
    return next(i for i, s in enumerate(plan["steps"]) if s["id"] == sid)


def insert_before(plan: dict, node_id: str, k: int, operator: str, params: dict | None = None,
                  extra_inputs_first: list[str] | None = None) -> str:
    """Insert `operator` on input k of node: node.inputs[k] <- new(old_ref)."""
    node = step(plan, node_id)
    nid = new_id(plan)
    ins = (extra_inputs_first or []) + [node["inputs"][k]]
    new = {"id": nid, "operator": operator, "inputs": ins}
    if params:
        new["params"] = dict(params)
    plan["steps"].insert(index_of(plan, node_id), new)
    node["inputs"][k] = nid
    return nid


def remove_step(plan: dict, sid: str) -> None:
    """Remove a single-input step and rewire its consumers to its input."""
    s = step(plan, sid)
    upstream = s["inputs"][0]
    plan["steps"] = [x for x in plan["steps"] if x["id"] != sid]
    for x in plan["steps"]:
        x["inputs"] = [upstream if r == sid else r for r in x["inputs"]]


def ancestors(plan: dict, sid: str) -> set[str]:
    """Ids of all steps that `sid` depends on, through any input."""
    seen: set[str] = set()
    todo = [sid]
    while todo:
        for ref in step(plan, todo.pop())["inputs"]:
            if not ref.startswith("src:") and ref not in seen:
                seen.add(ref)
                todo.append(ref)
    return seen


def lineage(plan: dict, ref: str, follow: int = 0):
    """Yield steps walking upstream from ref along input `follow` (or meta_from_input)."""
    while not ref.startswith("src:"):
        s = step(plan, ref)
        yield s
        ref = s["inputs"][s.get("_follow", follow) if len(s["inputs"]) > follow else 0]


def source_of(plan: dict, ref: str, kg=None) -> str:
    while not ref.startswith("src:"):
        s = step(plan, ref)
        idx = 0
        if kg is not None:
            idx = kg.operators[s["operator"]]["effects"].get("meta_from_input", 0)
        ref = s["inputs"][idx]
    return ref[4:]


def clone(plan: dict) -> dict:
    return copy.deepcopy(plan)
