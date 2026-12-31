"""Validate the graph, compile it to Rego and check the policies with OPA.

  python scripts/build.py
"""
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rspkg import RSPKG, Compiler, opa  # noqa: E402

kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)
phases = Counter(c["phase"] for c in kg.conditions.values())
print(f"graph: {len(kg.operators)} operators, {len(kg.conditions)} conditions ({phases['static']} static, {phases['runtime']} runtime)")
Compiler(kg).write(ROOT / "policies")
opa.check(ROOT / "policies")
print("policies compiled and checked -> policies/")
