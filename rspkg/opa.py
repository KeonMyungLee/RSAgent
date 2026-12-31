"""Thin wrapper around the OPA CLI (opa eval)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def opa_bin() -> str:
    for cand in (os.environ.get("OPA_BIN"), str(ROOT / "opa"), shutil.which("opa")):
        if cand and Path(cand).exists():
            return cand
    raise FileNotFoundError("OPA binary not found: set OPA_BIN or place ./opa in the project root")


def check(policy_dir: str | Path) -> None:
    subprocess.run([opa_bin(), "check", "--strict", str(policy_dir)], check=True, capture_output=True, text=True)


def evaluate(policy_dir: str | Path, query: str, input_doc: dict) -> list:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(input_doc, f, ensure_ascii=False)
        path = f.name
    try:
        res = subprocess.run([opa_bin(), "eval", "--format", "json", "-d", str(policy_dir), "-i", path, query],
                             check=True, capture_output=True, text=True)
    finally:
        os.unlink(path)
    out = json.loads(res.stdout)
    if not out.get("result"):
        return []
    return out["result"][0]["expressions"][0]["value"]


def collapse_cascades(violations: list) -> list:
    """Keep only root causes: when a step's input has the wrong type, its other
    pre-conditions are consequences, not independent problems."""
    typed = {v["node"] for v in violations if v["condition"] == "T_input_type"}
    return [v for v in violations if v["node"] not in typed or v["condition"] == "T_input_type"]


def _variant(policy_dir) -> str:
    return "dd" if (Path(policy_dir) / "data_driven.rego").exists() else "compiled"


def static_violations(policy_dir, static_input: dict, collapse: bool = True) -> list:
    q = "data.rspkg.dd.static_deny" if _variant(policy_dir) == "dd" else "data.rspkg.static.deny"
    vs = evaluate(policy_dir, q, static_input)
    if collapse:
        vs = collapse_cascades(vs)
    return sorted(vs, key=lambda v: (v["node"], v["condition"]))


def runtime_violations(policy_dir, runtime_input: dict) -> list:
    q = "data.rspkg.dd.runtime_deny" if _variant(policy_dir) == "dd" else "data.rspkg.runtime.deny"
    return sorted(evaluate(policy_dir, q, runtime_input), key=lambda v: v["condition"])
