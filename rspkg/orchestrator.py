"""Orchestrator: plan -> static verify/repair -> execute with runtime verify -> repair -> ...

The same loop implements every ablation used in the experiments:
  static   : run the static verifier before execution
  runtime  : run the runtime verifier after each step
  repair   : repair violations with the KG Repairer (otherwise detection blocks the run)
  feedback : "structured" (violation objects) or "string" (flattened error text -> external repairer)
"""
from __future__ import annotations

import copy
import json
import time
from dataclasses import dataclass, field

from . import opa
from .executor import MetaLogger, execute
from .kg import RSPKG
from .repairer import Repairer


@dataclass
class Config:
    name: str = "full"
    static: bool = True
    runtime: bool = True
    repair: bool = True
    repair_warnings: bool = True
    max_static_rounds: int = 12
    max_runtime_rounds: int = 4
    external_repairer: object | None = None   # e.g. an LLM repairer fed with string feedback


CONFIGS = {
    "no_verify":      Config("no_verify", static=False, runtime=False, repair=False),
    "static_only":    Config("static_only", static=True, runtime=False, repair=False),
    "runtime_only":   Config("runtime_only", static=False, runtime=True, repair=False),
    "detect_both":    Config("detect_both", static=True, runtime=True, repair=False),
    "full":           Config("full", static=True, runtime=True, repair=True),
    "full_no_warn":   Config("full_no_warn", static=True, runtime=True, repair=True, repair_warnings=False),
}


@dataclass
class RunTrace:
    status: str = "unknown"            # success | blocked_static | blocked_runtime | exception | escalated
    plan: dict | None = None
    sources: dict | None = None
    output: object = None
    static_violations: list = field(default_factory=list)
    runtime_violations: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    final_warnings: list = field(default_factory=list)   # warnings of the run whose output is returned
    edits: list = field(default_factory=list)
    executions: int = 0
    static_rounds: int = 0
    runtime_rounds: int = 0
    exception: str | None = None
    cycle: bool = False                # a repair returned a plan already tried (Algorithm 1)
    seconds: float = 0.0

    @property
    def detected(self) -> bool:
        return bool([v for v in self.static_violations + self.runtime_violations if v["severity"] == "error"]) \
            or self.exception is not None

    @property
    def repaired(self) -> bool:
        return bool(self.edits)


def violations_to_text(vs: list) -> str:
    """Flatten structured violations to an error string (the 'string feedback' ablation)."""
    return "\n".join(f"Error at step {v['node']}: {v['condition']} failed" for v in vs)


class Orchestrator:
    def __init__(self, kg: RSPKG, policy_dir, logger_dir=None):
        self.kg = kg
        self.policy_dir = policy_dir
        self.logger_dir = logger_dir

    @staticmethod
    def _key(plan, sources) -> str:
        return json.dumps([plan, sources], sort_keys=True, default=str)

    def _cycled(self, tr, seen) -> bool:
        k = self._key(tr.plan, tr.sources)
        if k in seen:
            tr.status, tr.cycle = "escalated", True
            return True
        seen.add(k)
        return False

    def _static(self, plan, sources):
        sin = self.kg.propagate(plan, sources)
        return sin, opa.static_violations(self.policy_dir, sin)

    def _repair(self, cfg: Config, plan, sources, vs, catalog, sin):
        if cfg.external_repairer is not None:
            return cfg.external_repairer.repair(plan, sources, vs, catalog, sin)
        return Repairer(self.kg, repair_warnings=cfg.repair_warnings).repair(plan, sources, vs, catalog, sin)

    def run(self, plan: dict, sources: dict, rasters: dict, catalog: dict | None = None,
            cfg: Config | None = None) -> RunTrace:
        cfg = cfg or CONFIGS["full"]
        t0 = time.perf_counter()
        tr = RunTrace(plan=copy.deepcopy(plan), sources=copy.deepcopy(sources))
        catalog = catalog or {}
        seen = {self._key(tr.plan, tr.sources)}      # plans already tried: a repair cycle escalates
        for _ in range(cfg.max_runtime_rounds + 1):
            # ------------------------------------------------ static phase
            if cfg.static:
                for _ in range(cfg.max_static_rounds):
                    tr.static_rounds += 1
                    sin, vs = self._static(tr.plan, tr.sources)
                    errs = [v for v in vs if v["severity"] == "error"]
                    tr.static_violations += errs
                    if not errs:
                        break
                    if not cfg.repair:
                        tr.status = "blocked_static"
                        tr.seconds = time.perf_counter() - t0
                        return tr
                    rr = self._repair(cfg, tr.plan, tr.sources, errs, catalog, sin)
                    if getattr(rr, "escalate_run", False) or not rr.changed:
                        tr.status = "escalated"
                        tr.seconds = time.perf_counter() - t0
                        return tr
                    tr.plan, tr.sources = rr.plan, rr.sources
                    tr.edits += [dict(e, phase="static") for e in rr.edits]
                    if self._cycled(tr, seen):
                        tr.seconds = time.perf_counter() - t0
                        return tr
                else:
                    tr.status = "escalated"
                    tr.seconds = time.perf_counter() - t0
                    return tr
            # ------------------------------------------------ execution + runtime phase
            data = {n: rasters[n] for n in tr.sources if n in rasters}
            tr.executions += 1
            try:
                res = execute(tr.plan, data, self.kg,
                              MetaLogger(self.logger_dir) if self.logger_dir else None,
                              self.policy_dir if cfg.runtime else None, stop_on_error=cfg.runtime)
            except Exception as exc:  # a tool crashed: loud, not silent
                tr.exception = f"{type(exc).__name__}: {exc}"
                tr.status = "exception"
                tr.seconds = time.perf_counter() - t0
                return tr
            errs = [v for v in res["violations"] if v["severity"] == "error"]
            warns = [v for v in res["violations"] if v["severity"] == "warning"]
            tr.runtime_violations += errs
            tr.warnings += warns
            actionable = errs + ([w for w in warns if (w.get("repair") or {}).get("action") not in (None, "none")]
                                 if cfg.repair and cfg.repair_warnings else [])
            if not actionable:
                last = tr.plan["steps"][-1]["id"]
                tr.output = res["results"].get(last)
                tr.final_warnings = warns
                tr.status = "success"
                tr.seconds = time.perf_counter() - t0
                return tr
            if not cfg.repair:
                tr.status = "blocked_runtime"
                tr.seconds = time.perf_counter() - t0
                return tr
            tr.runtime_rounds += 1
            sin = self.kg.propagate(tr.plan, tr.sources)
            rr = self._repair(cfg, tr.plan, tr.sources, actionable, catalog, sin)
            if getattr(rr, "escalate_run", False):
                tr.status = "escalated"
                tr.seconds = time.perf_counter() - t0
                return tr
            if not rr.changed:
                if errs:
                    tr.status = "escalated"
                    tr.seconds = time.perf_counter() - t0
                    return tr
                tr.output = res["results"].get(tr.plan["steps"][-1]["id"])
                tr.final_warnings = warns
                tr.status = "success"
                tr.seconds = time.perf_counter() - t0
                return tr
            tr.plan, tr.sources = rr.plan, rr.sources
            tr.edits += [dict(e, phase="runtime") for e in rr.edits]
            if self._cycled(tr, seen):
                tr.seconds = time.perf_counter() - t0
                return tr
        tr.status = "escalated"
        tr.seconds = time.perf_counter() - t0
        return tr
