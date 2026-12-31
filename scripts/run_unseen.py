"""RS-Fault-U: faults defined after the conditions were frozen, under the six RS-Fault configurations.

  python scripts/run_unseen.py [--seeds 1 2 3 4 5] [--tag _v071]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rspkg import RSPKG, Compiler, opa  # noqa: E402
from rspkg import rsfault as RF  # noqa: E402
from rspkg import unseen  # noqa: E402
from rspkg.orchestrator import CONFIGS  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", nargs="*", type=int, default=[1, 2, 3, 4, 5])
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    kg = RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml")
    pol = ROOT / "policies"
    Compiler(kg).write(pol)
    opa.check(pol)
    t0 = time.time()
    rows = RF.run(unseen.build_tasks(seeds=tuple(a.seeds)), configs=tuple(CONFIGS), kg=kg, policy_dir=pol)
    (ROOT / "reports" / f"unseen_results{a.tag}.json").write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    print(f"{len(rows)} runs, {time.time() - t0:.0f}s -> reports/unseen_results{a.tag}.json")


if __name__ == "__main__":
    main()
