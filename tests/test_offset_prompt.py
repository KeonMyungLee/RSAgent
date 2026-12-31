"""The BOA offset field reaches an LLM planner only when asked for, so stored prompts keep their cache keys."""
import json

from rspkg.llm import FreePlanner, source_brief

SRC = {"t1": {"type": "S2_L2A_stack", "date": "2025-01-01", "scaled": False, "boa_offset": "applied"}}


class Capture:
    def complete(self, prompt, system=None):
        self.prompt = prompt
        return "{}"


def prompt(kg, *extra):
    c = Capture()
    FreePlanner(kg, c, *extra).plan({"goal": "VegetationLossArea", "sources": SRC})
    return c.prompt


def test_field_only_on_request(kg):
    assert "boa_offset" not in source_brief(SRC)
    assert json.loads(source_brief(SRC, ("boa_offset",)))["t1"]["boa_offset"] == "applied"
    shown = prompt(kg, ("boa_offset",))
    assert '"boa_offset": "applied"' in shown
    assert shown.replace(', "boa_offset": "applied"', "") == prompt(kg)
