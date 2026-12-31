import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rspkg import RSPKG, Compiler, opa  # noqa: E402


@pytest.fixture(scope="session")
def kg():
    return RSPKG.load(ROOT / "kg" / "sentinel2_optical.yaml", check_tools=True)


@pytest.fixture(scope="session")
def policies(kg, tmp_path_factory):
    out = tmp_path_factory.mktemp("policies")
    Compiler(kg).write(out)
    opa.check(out)
    return out
