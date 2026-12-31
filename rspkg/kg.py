"""RS-PKG loading, validation, graph view, metadata propagation and enabler derivation.

One knowledge source, two roles:
  * planning  -> type-level paths (consumes/produces/realizes) + effects for metadata propagation
  * verifying -> conditions attached to edges, compiled to Rego by rspkg.compiler
Repair hints are *derived from the same graph*: an operator whose effects satisfy
a violated condition is an "enabler" of that condition.
"""
from __future__ import annotations

import copy
import importlib
import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path

import jsonschema
import networkx as nx
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schema" / "rspkg.schema.json"

EDGE_ENDPOINTS = {  # edge type -> (from kind, to kind)
    "consumes": ("operator", "data_type"),
    "produces": ("operator", "data_type"),
    "precedes": ("operator", "operator"),
    "alternative_of": ("operator", "operator"),
    "realizes": ("data_type", "product_type"),
}
EDGE_KIND = {"consumes": "pre", "produces": "post", "realizes": "post", "precedes": "pre"}


class KGValidationError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class RSPKG:
    raw: dict
    data_types: dict = field(default_factory=dict)
    product_types: dict = field(default_factory=dict)
    operators: dict = field(default_factory=dict)
    conditions: dict = field(default_factory=dict)
    edges: list = field(default_factory=list)

    # ------------------------------------------------------------ loading
    @classmethod
    def load(cls, path: str | Path, validate: bool = True, check_tools: bool = False) -> "RSPKG":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        kg = cls(raw=raw)
        kg.data_types = {d["id"]: d for d in raw["data_types"]}
        kg.product_types = {p["id"]: p for p in raw["product_types"]}
        kg.operators = {o["id"]: o for o in raw["operators"]}
        kg.conditions = {c["id"]: c for c in raw["conditions"]}
        kg.edges = raw["edges"]
        if validate:
            kg.validate(check_tools=check_tools)
        return kg

    def kind_of(self, node_id: str) -> str | None:
        for kind, table in (("data_type", self.data_types), ("product_type", self.product_types),
                            ("operator", self.operators), ("condition", self.conditions)):
            if node_id in table:
                return kind
        return None

    # --------------------------------------------------------- validation
    def validate(self, check_tools: bool = False) -> list[str]:
        """Raise KGValidationError on errors; return a list of warnings."""
        problems: list[str] = []
        warnings: list[str] = []
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        for err in jsonschema.Draft202012Validator(schema).iter_errors(self.raw):
            loc = "/".join(str(p) for p in err.absolute_path)
            problems.append(f"schema: {loc}: {err.message}")
        if problems:
            raise KGValidationError(problems)

        # unique ids across all node tables
        seen: dict[str, str] = {}
        for kind, items in (("data_type", self.raw["data_types"]), ("product_type", self.raw["product_types"]),
                            ("operator", self.raw["operators"]), ("condition", self.raw["conditions"])):
            for item in items:
                if item["id"] in seen:
                    problems.append(f"duplicate id {item['id']} ({seen[item['id']]} and {kind})")
                seen[item["id"]] = kind

        used_conditions: set[str] = set()
        consumes = defaultdict(int)
        produces = defaultdict(int)
        for i, e in enumerate(self.edges):
            want_from, want_to = EDGE_ENDPOINTS[e["type"]]
            if self.kind_of(e["from"]) != want_from:
                problems.append(f"edge[{i}] {e['type']}: 'from' {e['from']} must be a {want_from}")
            if self.kind_of(e["to"]) != want_to:
                problems.append(f"edge[{i}] {e['type']}: 'to' {e['to']} must be a {want_to}")
            if e["type"] == "consumes":
                consumes[e["from"]] += 1
            if e["type"] == "produces":
                produces[e["from"]] += 1
            for cid in e.get("requires", []):
                c = self.conditions.get(cid)
                if c is None:
                    problems.append(f"edge[{i}] requires unknown condition {cid}")
                    continue
                used_conditions.add(cid)
                expected = EDGE_KIND.get(e["type"])
                if expected and c["kind"] != expected:
                    problems.append(f"edge[{i}] {e['type']} requires {cid} of kind {c['kind']} (expected {expected})")
                if e["type"] == "precedes" and c["template"] != "ordering":
                    problems.append(f"edge[{i}] precedes must use an 'ordering' condition, got {cid}")
                if e["type"] == "precedes" and c["args"]["before"] != e["from"]:
                    problems.append(f"edge[{i}] ordering condition {cid} names {c['args']['before']}, edge says {e['from']}")
                if e["type"] == "realizes" and c["phase"] != "static":
                    problems.append(f"edge[{i}] realizes condition {cid} must be static")

        for op_id, op in self.operators.items():
            if consumes[op_id] == 0:
                problems.append(f"operator {op_id} has no consumes edge")
            if produces[op_id] == 0:
                problems.append(f"operator {op_id} has no produces edge")
            out_t = op["effects"].get("output_type")
            if out_t and out_t not in self.data_types:
                problems.append(f"operator {op_id}: effects.output_type {out_t} is not a data type")
            declared = {e["to"] for e in self.edges if e["type"] == "produces" and e["from"] == op_id}
            effective = {out_t} if out_t else {e["to"] for e in self.edges if e["type"] == "consumes" and e["from"] == op_id}
            if declared and effective and not effective <= declared:
                problems.append(f"operator {op_id}: effects produce {effective} but produces edges say {declared}")
            for attr, param in op["effects"].get("set_from_param", {}).items():
                if param not in op.get("params", {}):
                    problems.append(f"operator {op_id}: set_from_param uses undeclared param {param}")
            if check_tools:
                mod, _, fn = op["tool_ref"].rpartition(".")
                try:
                    getattr(importlib.import_module(mod), fn)
                except (ImportError, AttributeError) as exc:
                    problems.append(f"operator {op_id}: tool_ref {op['tool_ref']} not importable ({exc})")

        for cid in self.conditions:
            if cid not in used_conditions:
                warnings.append(f"condition {cid} is not attached to any edge")

        unreachable = self.unreachable_products()
        for p in unreachable:
            problems.append(f"product {p} is not reachable from any source data type")

        if problems:
            raise KGValidationError(problems)
        return warnings

    # --------------------------------------------------------- graph view
    def to_networkx(self) -> nx.MultiDiGraph:
        g = nx.MultiDiGraph()
        for kind, table in (("data_type", self.data_types), ("product_type", self.product_types),
                            ("operator", self.operators), ("condition", self.conditions)):
            for nid in table:
                g.add_node(nid, kind=kind)
        for i, e in enumerate(self.edges):
            g.add_edge(e["from"], e["to"], key=i, type=e["type"], requires=e.get("requires", []))
            for cid in e.get("requires", []):
                g.add_edge(f"{e['from']}->{e['to']}", cid, type="requires")
        return g

    def source_types(self) -> list[str]:
        produced_by_non_loop = set()
        for op_id in self.operators:
            ins = {e["to"] for e in self.edges if e["type"] == "consumes" and e["from"] == op_id}
            outs = {e["to"] for e in self.edges if e["type"] == "produces" and e["from"] == op_id}
            produced_by_non_loop |= outs - ins
        return [t for t in self.data_types if t not in produced_by_non_loop]

    def type_paths(self, source: str, product: str, max_len: int = 8) -> list[list[str]]:
        """Type-changing operator chains from a source data type to a product type.

        Operators that map a type to itself (masking, scaling, resampling ...) are not part of
        these core paths; they are inserted as enablers when a condition requires them.
        """
        consumes = defaultdict(set)   # type -> ops consuming it
        produces = defaultdict(set)   # op -> types
        for e in self.edges:
            if e["type"] == "consumes":
                consumes[e["to"]].add(e["from"])
            elif e["type"] == "produces":
                produces[e["from"]].add(e["to"])
        realizers = {e["from"] for e in self.edges if e["type"] == "realizes" and e["to"] == product}
        paths: list[list[str]] = []
        queue = deque([(source, [])])
        while queue:
            t, ops = queue.popleft()
            if t in realizers and ops:
                paths.append(ops)
            if len(ops) >= max_len:
                continue
            for op in sorted(consumes[t]):
                for out_t in sorted(produces[op]):
                    if out_t == t:
                        continue
                    queue.append((out_t, ops + [op]))
        return paths

    def unreachable_products(self) -> list[str]:
        sources = self.source_types()
        return [p for p in self.product_types if not any(self.type_paths(s, p) for s in sources)]

    # --------------------------------------------------- condition lookup
    def conditions_for(self, operator: str, edge_type: str) -> list[dict]:
        out = []
        for e in self.edges:
            if e["type"] == edge_type and (e["from"] == operator or (edge_type == "precedes" and e["to"] == operator)):
                out += [self.conditions[c] for c in e.get("requires", [])]
        return out

    def enablers(self, cond_id: str) -> list[str]:
        """Operators whose effects make the condition hold (derived, not hand-written)."""
        c = self.conditions[cond_id]
        t, a = c["template"], c["args"]
        found = []
        for op_id, op in self.operators.items():
            eff = op["effects"]
            if t == "attr_equals" and eff.get("set", {}).get(a["attr"]) == a["value"]:
                found.append(op_id)
            elif t in ("uniform_band_attr", "param_bands_uniform") and eff.get("set_uniform", {}).get("attr") == a["attr"]:
                found.append(op_id)
            elif t in ("equal_across_inputs", "attr_not_in") and a["attr"] in eff.get("set_from_param", {}):
                found.append(op_id)
            elif t == "equal_across_inputs" and eff.get("set_uniform", {}).get("attr") == a["attr"]:
                found.append(op_id)
            elif t == "equal_across_inputs" and a["attr"] in eff.get("aligns", []):
                found.append(op_id)
        if t == "ordering":
            found.append(a["before"])
        if t == "stat_range" and a["stat"] == "nodata_ratio":
            found += [e["from"] for e in self.edges if e["type"] == "alternative_of"]
        return sorted(set(found))

    # ------------------------------------------------ static propagation
    def apply_effects(self, operator: str, inputs: list[dict], params: dict | None = None) -> dict:
        """Predict output metadata from input metadata using the operator's KG effects."""
        params = params or {}
        eff = self.operators[operator]["effects"]
        first = inputs[eff.get("meta_from_input", 0)] if inputs else {}
        out = copy.deepcopy(first)
        for k in ("transform", "shape", "stats"):   # runtime-only facts are not predicted
            out.pop(k, None)
        out["type"] = eff.get("output_type", first.get("type"))
        rb = eff.get("resolution_from_band")
        for attr, value in eff.get("set", {}).items():
            out[attr] = copy.deepcopy(value)
        if "bands" in eff.get("set", {}):
            src_res = first.get("resolution_m", {})
            if rb == "first":
                rb = (first.get("bands") or [None])[0]
            out["resolution_m"] = {b: src_res.get(rb) for b in out["bands"]}
        if eff.get("bands_from_param"):
            name = params.get(eff["bands_from_param"])
            rb_param = params.get(eff.get("resolution_from_param_band", ""), None)
            out["bands"] = [name] if name else []
            out["resolution_m"] = {name: first.get("resolution_m", {}).get(rb_param)} if name else {}
        if eff.get("drop_bands"):
            out["bands"] = [b for b in out.get("bands", []) if b not in eff["drop_bands"]]
            out["resolution_m"] = {b: r for b, r in out.get("resolution_m", {}).items() if b in out["bands"]}
        for attr, param in eff.get("set_from_param", {}).items():
            out[attr] = params.get(param, self.operators[operator].get("params", {}).get(param, {}).get("default"))
        if "set_uniform" in eff:
            su = eff["set_uniform"]
            out[su["attr"]] = {b: su["value"] for b in out.get("bands", [])}
        for attr in eff.get("aligns", []):      # aligned attributes come from the reference (input 0)
            if inputs and attr in inputs[0]:
                out[attr] = copy.deepcopy(inputs[0][attr])
        if inputs and "transform" in eff.get("aligns", []):      # on the reference's grid, so with its pixel size
            size = inputs[0].get("resolution_m", {})             # band by band; a band the reference lacks: its first band
            first_band = size.get((inputs[0].get("bands") or [None])[0])
            out["resolution_m"] = {b: size.get(b, first_band) for b in out.get("bands", [])}
        if eff.get("merge_dates"):
            out["date"] = "/".join(sorted(str(i.get("date")) for i in inputs))
        return out

    def propagate(self, plan: dict, sources: dict[str, dict]) -> dict:
        """Turn a plan (steps referencing sources or earlier steps) into the static OPA input."""
        produced: dict[str, dict] = {}
        steps = []
        for step in plan["steps"]:
            ins = []
            for ref in step["inputs"]:
                if ref.startswith("src:"):
                    ins.append(copy.deepcopy(sources[ref[4:]]))
                else:
                    ins.append(copy.deepcopy(produced[ref]))
            out = self.apply_effects(step["operator"], ins, step.get("params"))
            produced[step["id"]] = out
            steps.append({"id": step["id"], "operator": step["operator"], "params": step.get("params", {}),
                          "input_refs": list(step["inputs"]), "inputs": ins, "output": out})
        return {"plan": {"goal": plan.get("goal"), "steps": steps}}
