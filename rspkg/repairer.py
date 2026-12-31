"""Repairer: turns structured violations into local plan edits, using only the KG.

Each violation carries {condition, template, node, input, observed, enablers, repair, args}.
The action is the KG-declared `repair.action` (default: insert_enabler when the KG yields
an enabler, else escalate). Actions are local: they touch the violating node, one of its
inputs, or the step that set the offending attribute (its "setter" on the lineage).

Returns a RepairResult with the edited plan and a log of edits. Unrepairable violations are
reported as `escalations` (the orchestrator may then ask the planner for another candidate).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date

from .kg import RSPKG
from . import planutil as pu


@dataclass
class RepairResult:
    plan: dict
    sources: dict
    edits: list = field(default_factory=list)
    escalations: list = field(default_factory=list)
    escalate_run: bool = False      # a decision-maker (e.g. negotiation) asks the orchestrator to stop and ask the user

    @property
    def changed(self) -> bool:
        return bool(self.edits)


def _days_apart(a, b) -> float:
    try:
        return abs((date.fromisoformat(str(a)[:10]) - date.fromisoformat(str(b)[:10])).days)
    except ValueError:
        return float("inf")


class Repairer:
    max_single_alternatives = 2      # cloudy scene: alternatives tried alone before compositing all of them

    def __init__(self, kg: RSPKG, repair_warnings: bool = True):
        self.kg = kg
        self.repair_warnings = repair_warnings

    # ----------------------------------------------------------- lineage helpers
    def _follow(self, st: dict, attr: str | None = None) -> int:
        """The input that a step's output metadata (or its attribute `attr`) comes from."""
        eff = self.kg.operators[st["operator"]]["effects"]
        return 0 if attr in eff.get("aligns", []) else eff.get("meta_from_input", 0)   # aligned: from the reference

    def _shared_params(self, plan: dict, op: str) -> dict:
        """Settings for an inserted step: those that all steps of the same operator in the plan share, else none."""
        ps = [s.get("params") or {} for s in plan["steps"] if s["operator"] == op]
        return copy.deepcopy(ps[0]) if ps and all(p == ps[0] for p in ps) else {}

    def _sets(self, op: str, attr: str) -> bool:
        eff = self.kg.operators[op]["effects"]
        return attr in eff.get("set", {}) or attr in eff.get("set_from_param", {})

    def setter(self, plan: dict, ref: str, attr: str) -> dict | None:
        """Nearest upstream step (starting at ref) whose effects set `attr`."""
        while not ref.startswith("src:"):
            st = pu.step(plan, ref)
            if self._sets(st["operator"], attr):
                return st
            ref = st["inputs"][self._follow(st, attr)]
        return None

    def source(self, plan: dict, ref: str) -> str:
        while not ref.startswith("src:"):
            st = pu.step(plan, ref)
            ref = st["inputs"][self._follow(st)]
        return ref[4:]

    def _io_types(self, op: str) -> tuple[frozenset, frozenset]:
        ins = frozenset(e["to"] for e in self.kg.edges if e["type"] == "consumes" and e["from"] == op)
        outs = frozenset(e["to"] for e in self.kg.edges if e["type"] == "produces" and e["from"] == op)
        return ins, outs

    def _self_type(self, op: str) -> bool:
        ins, outs = self._io_types(op)
        return bool(ins) and ins == outs

    def _same_signature(self, a: str, b: str) -> bool:
        return self._io_types(a) == self._io_types(b)

    def _enabler_for_input(self, v: dict, in_type: str | None) -> str | None:
        for e in v["enablers"]:
            ins, _ = self._io_types(e)
            if in_type is None or in_type in ins:
                return e
        return v["enablers"][0] if v["enablers"] else None

    def insertion_point(self, plan: dict, sin: dict | None, node: str, k: int, enabler: str) -> tuple[str, int]:
        """Most downstream (step, input) on the lineage of node.inputs[k] whose type the enabler consumes."""
        ins, _ = self._io_types(enabler)
        if sin is None:
            return node, k
        metas = {s["id"]: s for s in sin["plan"]["steps"]}
        cur, kk = node, k
        while True:
            m = metas.get(cur)
            if m is None:
                return node, k
            if m["inputs"][kk].get("type") in ins:
                return cur, kk
            ref = pu.step(plan, cur)["inputs"][kk]
            if ref.startswith("src:"):
                return node, k
            up = pu.step(plan, ref)
            cur, kk = up["id"], self._follow(up)

    def _scaled_like(self, plan: dict, sources: dict, ref: str, alt: str, before: int) -> tuple[str, int]:
        """Input for a new branch on source `alt` in the same radiometric state as `ref`: if `ref` was scaled
        upstream and `alt` is still DN, copy that scaling step (at plan index `before`). Returns (ref, steps added)."""
        s = self.setter(plan, ref, "scaled")
        if s is None or sources[alt].get("scaled"):
            return f"src:{alt}", 0
        new = {"id": pu.new_id(plan), "operator": s["operator"], "inputs": [f"src:{alt}"]}
        if s.get("params"):
            new["params"] = copy.deepcopy(s["params"])
        plan["steps"].insert(before, new)
        return new["id"], 1

    # ------------------------------------------------------------------ actions
    def _fix_attr(self, plan, sources, v, ref, attr, log, want=None) -> bool:
        """Shared logic for attr_equals / attr_not_in / goal conditions on a lineage."""
        st = self.setter(plan, ref, attr)
        if st is not None:
            repl = next((e for e in v["enablers"] if e != st["operator"] and self._same_signature(e, st["operator"])), None)
            if repl:
                log.append({"action": "replace_producer", "step": st["id"], "from": st["operator"], "to": repl,
                            "condition": v["condition"]})
                st["operator"] = repl
                return True
            if self._self_type(st["operator"]):
                same = [st]
                if v.get("template") == "attr_not_in":     # other branches that go through the same rejected value (a CRS)
                    p = self.kg.operators[st["operator"]]["effects"].get("set_from_param", {}).get(attr)
                    up = pu.ancestors(plan, v["node"])
                    same += [s for s in plan["steps"] if p and s is not st and s["id"] in up and s["operator"] == st["operator"]
                             and (s.get("params") or {}).get(p) == (st.get("params") or {}).get(p)]
                for s in same:
                    pu.remove_step(plan, s["id"])
                    log.append({"action": "remove_step", "step": s["id"], "operator": s["operator"],
                                "condition": v["condition"]})
                return True
        return False

    def repair_one(self, plan: dict, sources: dict, catalog: dict, v: dict, static_input: dict) -> tuple[list, str | None]:
        log: list = []
        action = (v.get("repair") or {}).get("action", "auto")   # auto = template-driven local repair
        t, a = v.get("template"), v.get("args", {})
        node = v["node"]
        k = v.get("input")
        sin_step = next((s for s in static_input["plan"]["steps"] if s["id"] == node), None) if static_input else None

        if action == "none":
            return log, None
        if action == "escalate":
            return log, "escalate"
        if action == "set_effect_param":      # the goal needs a stronger setting of the step that set this attribute
            st = self.setter(plan, node, a["attr"])
            if st is None:
                return log, "escalate"
            op = self.kg.operators[st["operator"]]
            p = op["effects"].get("set_from_param", {}).get(a["attr"])
            if p is None:
                return log, "escalate"
            old = st.get("params", {}).get(p, op["params"][p].get("default"))
            new = a["min"] if t == "attr_min" else sorted({*(old or []), *a["required"]})
            st.setdefault("params", {})[p] = new       # C_same_mask* then copies it to the other dates
            log.append({"action": "set_params", "step": st["id"], "operator": st["operator"], "param": p, "from": old, "to": new,
                        "condition": v["condition"]})
            return log, None
        if action == "swap_inputs":
            st = pu.step(plan, node)
            st["inputs"] = st["inputs"][::-1]
            log.append({"action": "swap_inputs", "step": node, "condition": v["condition"]})
            return log, None
        if action == "retype":
            return self._retype(plan, v, log)

        if action == "clamp_param":
            action = "insert_enabler"  # falls through to template logic below
        if t == "param_range":
            st = pu.step(plan, node)
            p = a["param"]
            default = self.kg.operators[st["operator"]].get("params", {}).get(p, {}).get("default")
            if default is None:
                return log, "escalate (no KG default; the value encodes user intent)"
            val = st.get("params", {}).get(p)
            st.setdefault("params", {})[p] = default
            log.append({"action": "set_param_default", "step": node, "param": p, "from": val, "to": default,
                        "condition": v["condition"]})
            return log, None

        if t == "param_includes":                      # keep the caller's values and add the required ones
            st = pu.step(plan, node)
            old = st.get("params", {}).get(a["param"], a.get("default"))
            new = sorted({*(old or []), *a["required"]})
            st.setdefault("params", {})[a["param"]] = new
            log.append({"action": "set_params", "step": node, "operator": st["operator"], "param": a["param"], "from": old, "to": new,
                        "condition": v["condition"]})
            return log, None

        if action == "rebind_bands":
            st = pu.step(plan, node)
            o = v.get("observed") or {}
            if "param" not in o or not sin_step:
                return log, "escalate"
            roles = a.get("roles", {})
            have = sin_step["inputs"][0].get("bands", [])
            cand = [b for b in have if roles.get(b) == o["expected"]]
            if not cand:
                return log, "escalate (no band with the required role in the input)"
            old = st.setdefault("params", {}).get(o["param"])
            st["params"][o["param"]] = cand[0]
            log.append({"action": "rebind_bands", "step": node, "param": o["param"], "from": old, "to": cand[0],
                        "role": o["expected"], "condition": v["condition"]})
            return log, None

        if action == "correct_source":        # runtime evidence contradicts catalog metadata: fix it, re-plan statically
            st = pu.step(plan, node)
            src = self.source(plan, st["inputs"][0])
            for attr, val in (v["repair"].get("correct_input") or {}).items():
                sources[src][attr] = val
                log.append({"action": "correct_source_metadata", "source": src, "attr": attr, "value": val,
                            "condition": v["condition"]})
            return log, None

        if action == "remove_step":
            st = pu.step(plan, node)
            src = self.source(plan, st["inputs"][0])
            for attr, val in (v["repair"].get("correct_input") or {}).items():
                sources[src][attr] = val
                log.append({"action": "correct_source_metadata", "source": src, "attr": attr, "value": val,
                            "condition": v["condition"]})
            pu.remove_step(plan, node)
            log.append({"action": "remove_step", "step": node, "operator": st["operator"], "condition": v["condition"]})
            return log, None

        if action == "align_inputs":
            st = pu.step(plan, node)
            r = int(v.get("_ref", 0))                      # which input is the reference grid (negotiable)
            ref0 = st["inputs"][r]
            for i in range(len(st["inputs"])):
                if i == r:
                    continue
                nid = pu.insert_before(plan, node, i, "align_to_reference", extra_inputs_first=[ref0])
                log.append({"action": "insert", "operator": "align_to_reference", "step": nid, "before": node,
                            "input": i, "condition": v["condition"]})
            return log, None

        if action == "use_alternative":
            st = pu.step(plan, node)
            src = self.source(plan, st["inputs"][0])
            if not v.get("_compose"):
                # an alternative that is clear enough by itself replaces the scene: a composite of two scenes is their
                # mean, so thin cloud that passed the mask would stay in. Compositing is the fallback.
                slot = catalog.get(src, {}).get("slot", src)
                untried = [n for n, m in catalog.items() if m.get("slot") == slot and n not in sources]
                rejected = [n for n, m in sources.items() if m.get("too_cloudy_for") == slot]
                if untried and len(rejected) < self.max_single_alternatives:
                    new = min(untried, key=lambda n: _days_apart(catalog[n].get("date"), sources[slot].get("date")))
                    sources[new] = copy.deepcopy(catalog[new])
                    sources[src]["too_cloudy_for"] = slot          # no longer used by the plan; kept for the fallback
                    for x in plan["steps"]:
                        x["inputs"] = [f"src:{new}" if r == f"src:{src}" else r for r in x["inputs"]]
                    log.append({"action": "use_alternative", "mode": "replace", "replaced": src, "added_sources": [new],
                                "after": node, "condition": v["condition"]})
                    return log, None
                for n in rejected:
                    del sources[n]["too_cloudy_for"]
                alts = rejected + untried
            else:
                alts = [n for n, m in catalog.items() if m.get("slot") == src and n not in sources]
            if v.get("_alts") is not None:                 # negotiation may restrict which acquisitions to add
                alts = [n for n in alts if n in v["_alts"]]
            if not alts:
                return log, "escalate"
            new_masks = []
            for alt in alts:
                if alt not in sources:
                    sources[alt] = copy.deepcopy(catalog[alt])
                after = new_masks[-1] if new_masks else node    # keep insertion order (fixes >1 alternative)
                at = pu.index_of(plan, after) + 1
                ref, added = self._scaled_like(plan, sources, st["inputs"][0], alt, at)
                mid = pu.new_id(plan)
                new = {"id": mid, "operator": st["operator"], "inputs": [ref]}
                if st.get("params"):                       # same masking (e.g. water) for every composited scene
                    new["params"] = copy.deepcopy(st["params"])
                plan["steps"].insert(at + added, new)
                new_masks.append(mid)
            cid = pu.new_id(plan)
            consumers = [x for x in plan["steps"] if node in x["inputs"]]
            plan["steps"].insert(pu.index_of(plan, new_masks[-1]) + 1,
                                 {"id": cid, "operator": "temporal_median_composite", "inputs": [node, *new_masks]})
            for x in consumers:
                x["inputs"] = [cid if r == node else r for r in x["inputs"]]
            log.append({"action": "use_alternative", "composite": cid, "added_sources": alts, "after": node,
                        "condition": v["condition"]})
            return log, None

        if action == "reselect_source":
            st = pu.step(plan, node)
            idxs = [k] if k is not None else list(range(1, len(st["inputs"]))) or [0]
            need = set(a["required"]) if t == "subset" else (
                {b for p in a["band_params"] if (b := st.get("params", {}).get(p))} if t == "param_bands_present" else set())
            if t == "min_inputs":
                src = self.source(plan, st["inputs"][0])
                alts = [n for n, m in catalog.items() if m.get("slot") == src and n not in sources]
                if not alts:
                    return log, "escalate"
                sources[alts[0]] = copy.deepcopy(catalog[alts[0]])
                upstream = [x for x in plan["steps"] if x["id"] == st["inputs"][0]]
                op = upstream[0]["operator"] if upstream else None
                if op:
                    ref, _ = self._scaled_like(plan, sources, upstream[0]["inputs"][0], alts[0], pu.index_of(plan, node))
                    mid = pu.new_id(plan)
                    plan["steps"].insert(pu.index_of(plan, node), {"id": mid, "operator": op, "inputs": [ref]})
                    st["inputs"].append(mid)
                else:
                    st["inputs"].append(f"src:{alts[0]}")
                log.append({"action": "reselect_source", "added": alts[0], "step": node, "condition": v["condition"]})
                return log, None
            for i in idxs:
                src = self.source(plan, st["inputs"][i])
                used_dates = {m.get("date") for n, m in sources.items()}
                cands = []
                for n, m in catalog.items():
                    if m.get("slot") != src or n in sources:
                        continue
                    if not need <= set(m.get("bands", [])):
                        continue
                    if t == "distinct_across_inputs" and m.get(a["attr"]) in used_dates:
                        continue
                    cands.append(n)
                if v.get("_pick") is not None:            # negotiation chose which acquisition to use
                    cands = [n for n in cands if n == v["_pick"]]
                if not cands:
                    return log, "escalate"
                new = cands[0]
                sources[new] = copy.deepcopy(catalog[new])
                for x in plan["steps"]:
                    x["inputs"] = [f"src:{new}" if r == f"src:{src}" else r for r in x["inputs"]]
                log.append({"action": "reselect_source", "replaced": src, "by": new, "condition": v["condition"]})
            return log, None

        # ------------------------------------------------- insert_enabler (default)
        st = pu.step(plan, node)
        if t == "attr_equals" and k is None:          # goal condition on the last step
            if a["attr"] == "type":
                return log, "escalate"
            if self._fix_attr(plan, sources, v, node, a["attr"], log):
                return log, None
            return log, "escalate"

        if t in ("attr_equals", "attr_not_in"):
            ref = st["inputs"][k]
            in_type = (sin_step or {}).get("inputs", [{}] * (k + 1))[k].get("type") if sin_step else None
            st_setter = self.setter(plan, ref, a["attr"])
            conflicting = st_setter is not None
            if conflicting and self._fix_attr(plan, sources, v, ref, a["attr"], log):
                return log, None
            en = self._enabler_for_input(v, in_type)
            if en is None:
                return log, "escalate"
            if t == "attr_not_in":
                return log, "escalate"
            params = self._shared_params(plan, en)
            at_node, at_k = self.insertion_point(plan, static_input, node, k, en)
            nid = pu.insert_before(plan, at_node, at_k, en, copy.deepcopy(params))
            log.append({"action": "insert", "operator": en, "step": nid, "before": at_node, "input": at_k,
                        "condition": v["condition"]})
            return log, None

        if t in ("uniform_band_attr", "ordering", "param_bands_uniform"):
            kk = k if k is not None else 0
            in_type = sin_step["inputs"][kk].get("type") if sin_step else None
            en = self._enabler_for_input(v, in_type)
            if en is None:
                return log, "escalate"
            at_node, at_k = self.insertion_point(plan, static_input, node, kk, en)
            nid = pu.insert_before(plan, at_node, at_k, en, self._shared_params(plan, en))
            log.append({"action": "insert", "operator": en, "step": nid, "before": at_node, "input": at_k,
                        "condition": v["condition"]})
            return log, None

        if t == "equal_across_inputs":
            attr = a["attr"]
            r = int(v.get("_ref", 0))                      # which input the others are matched to (negotiable)
            ref_meta = sin_step["inputs"][r] if sin_step else {}
            for i in range(len(st["inputs"])):
                if i == r:
                    continue
                mi = sin_step["inputs"][i] if sin_step else {}
                same = ([round(x) for x in sorted(ref_meta.get(attr, {}).values()) if x is not None]
                        == [round(x) for x in sorted(mi.get(attr, {}).values()) if x is not None]
                        if a.get("compare") == "values" else ref_meta.get(attr) == mi.get(attr))
                if same:
                    continue
                s_i = self.setter(plan, st["inputs"][i], attr)
                s_0 = self.setter(plan, st["inputs"][r], attr)
                # (a) the deviating input was produced by a different producer -> match the reference producer
                if s_i is not None and s_0 is not None and s_i["operator"] != s_0["operator"] \
                        and self._same_signature(s_i["operator"], s_0["operator"]):
                    log.append({"action": "replace_producer", "step": s_i["id"], "from": s_i["operator"],
                                "to": s_0["operator"], "condition": v["condition"]})
                    s_i["operator"] = s_0["operator"]
                    if s_0.get("params"):
                        s_i["params"] = dict(s_0["params"])
                    else:
                        s_i.pop("params", None)
                    continue
                # (a2) same producer, other parameters (e.g. two cloud masks with different classes) -> copy the
                #      reference producer's parameters
                if s_i is not None and s_0 is not None and s_i["operator"] == s_0["operator"] \
                        and attr in self.kg.operators[s_i["operator"]]["effects"].get("set_from_param", {}) \
                        and s_i.get("params") != s_0.get("params"):
                    old = copy.deepcopy(s_i.get("params"))
                    if s_0.get("params"):
                        s_i["params"] = copy.deepcopy(s_0["params"])
                    else:
                        s_i.pop("params", None)
                    log.append({"action": "set_params", "step": s_i["id"], "operator": s_i["operator"], "from": old,
                                "to": s_0.get("params"), "condition": v["condition"]})
                    continue
                # (b) the deviation comes from a self-type step that set it (e.g. a stray reproject) -> undo it
                if s_i is not None and s_i["operator"] in v["enablers"] and self._self_type(s_i["operator"]):
                    pu.remove_step(plan, s_i["id"])
                    log.append({"action": "remove_step", "step": s_i["id"], "operator": s_i["operator"],
                                "condition": v["condition"]})
                    continue
                # (c) insert an enabler that sets attr to the reference value
                en = self._enabler_for_input(v, mi.get("type"))
                if en is None:
                    # no operator copies attr from a parameter; one that sets it to a fixed value (scaled: true)
                    # still works on whichever of the two inputs lacks that value
                    for j, want in ((i, ref_meta.get(attr)), (r, mi.get(attr))):
                        fix = next((o for o, d in self.kg.operators.items() if want is not None and self._self_type(o)
                                    and d["effects"].get("set", {}).get(attr) == want), None)
                        if fix:
                            nid = pu.insert_before(plan, node, j, fix)
                            log.append({"action": "insert", "operator": fix, "step": nid, "before": node, "input": j,
                                        "condition": v["condition"]})
                            return log, None
                    return log, "escalate"
                eff = self.kg.operators[en]["effects"]
                params = {p: ref_meta.get(at) for at, p in eff.get("set_from_param", {}).items()}
                if self.kg.operators[en].get("arity", 1) == 2:     # e.g. align_to_reference(ref, target)
                    at_node, at_k = node, i
                    nid = pu.insert_before(plan, node, i, en, params or None, extra_inputs_first=[st["inputs"][r]])
                else:
                    at_node, at_k = self.insertion_point(plan, static_input, node, i, en)
                    nid = pu.insert_before(plan, at_node, at_k, en, params or None)
                log.append({"action": "insert", "operator": en, "step": nid, "before": at_node, "input": at_k,
                            "params": params, "condition": v["condition"]})
            return log, None

        return log, "escalate"

    # ------------------------------------------------------------------ type-directed repair
    def _retype(self, plan: dict, v: dict, log: list) -> tuple[list, str | None]:
        """T_input_type: the step got an input type its operator does not consume. Swap the operator for the one
        operator that consumes that type, produces a type every consumer of the step accepts, keeps the step's arity
        and takes its parameters. Several candidates are narrowed to the goal product's
        change_direction; escalate when there is none or still more than one."""
        st = pu.step(plan, v["node"])
        got = v.get("observed")
        consumes, produces = {}, {}
        for e in self.kg.edges:
            if e["type"] == "consumes":
                consumes.setdefault(e["from"], set()).add(e["to"])
            elif e["type"] == "produces":
                produces[e["from"]] = e["to"]
        users = [s for s in plan["steps"] if st["id"] in s.get("inputs", [])]
        if not users:
            return log, "escalate (type error at the last step: no consumer to infer the intended output)"
        need = set.intersection(*(consumes.get(u["operator"], set()) for u in users))
        arity = lambda o: self.kg.operators[o].get("arity", 1)
        cands = [o for o in self.kg.operators
                 if o != st["operator"] and got in consumes.get(o, set()) and produces.get(o) in need
                 and arity(o) == arity(st["operator"])
                 and set(st.get("params", {})) <= set(self.kg.operators[o].get("params", {}))]
        if len(cands) > 1:            # e.g. threshold_change / threshold_loss: the goal product decides the direction
            want = self.kg.product_types.get(plan.get("goal"), {}).get("change_direction")
            cands = [o for o in cands if self.kg.operators[o]["effects"].get("set", {}).get("change_direction") == want]
        eff = self.kg.operators[st["operator"]]["effects"]
        if not cands and eff.get("aligns"):
            # an alignment put before the index: feed its target on unaligned; the grid checks (C_same_grid,
            # C_same_shape) at the difference insert the alignment again where the operator accepts the type
            target = st["inputs"][eff.get("meta_from_input", 0)]
            plan["steps"].remove(st)
            for u in plan["steps"]:
                u["inputs"] = [target if r == st["id"] else r for r in u["inputs"]]
            log.append({"action": "remove_step", "step": st["id"], "operator": st["operator"], "condition": v["condition"]})
            return log, None
        if len(cands) != 1:
            return log, f"escalate (type-directed repair found {len(cands)} candidate operators)"
        old = st["operator"]
        st["operator"] = cands[0]
        log.append({"action": "retype", "step": st["id"], "from": old, "to": cands[0], "input_type": got,
                    "condition": v["condition"]})
        return log, None

    # ------------------------------------------------------------------ driver
    def repair(self, plan: dict, sources: dict, violations: list, catalog: dict | None = None,
               static_input: dict | None = None, per_round: int = 1) -> RepairResult:
        """Apply repairs for up to `per_round` distinct nodes (one violation per node)."""
        plan = copy.deepcopy(plan)
        sources = copy.deepcopy(sources)
        catalog = catalog or {}
        res = RepairResult(plan=plan, sources=sources)
        # plan repairs before doubting catalog metadata (correct_source), so an already-scaled input (mean < 0)
        # is fixed by removing the scaling step, not by restoring an offset
        pos = {s["id"]: i for i, s in enumerate(plan["steps"])}
        # upstream first (a fix upstream can clear the violations below it), type errors last;
        # a wrongly bound band is rebound before another scene is sought for it
        order = sorted(violations, key=lambda v: (v["severity"] != "error", v["condition"] == "T_input_type",
                                                  (v.get("repair") or {}).get("action") == "correct_source",
                                                  pos.get(v["node"], 0), v.get("template") == "param_bands_present"))
        touched: set = set()
        for v in order:
            if v["severity"] == "warning" and not self.repair_warnings:
                continue
            if v["node"] in touched:
                continue
            if len(touched) >= per_round:
                break
            try:
                edits, esc = self.repair_one(plan, sources, catalog, v, static_input)
            except (StopIteration, KeyError, IndexError) as exc:   # plan no longer has the node, etc.
                edits, esc = [], f"escalate ({type(exc).__name__})"
            if esc:
                res.escalations.append({"condition": v["condition"], "node": v["node"], "reason": esc})
            res.edits += edits
            if edits:
                touched.add(v["node"])
        return res
