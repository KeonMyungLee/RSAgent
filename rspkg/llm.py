"""LLM clients and LLM-based baselines (tests use ScriptedLLM).

Backends (make_llm):
  claude-cli   Claude Code in non-interactive mode (`claude -p`), using the Claude Code login on this
               machine (Pro/Max subscription or Console account) -- no API key in the code
  anthropic    Messages API, needs ANTHROPIC_API_KEY
  openai       any OpenAI-compatible /chat/completions server (Ollama, vLLM, LM Studio, OpenAI ...)
All backends expose .complete(prompt, system=None) -> str and the counters calls/tokens_in/tokens_out.
CachedLLM wraps any backend with a JSONL response cache (resume interrupted runs, exact re-analysis).

Baselines (research plan, section 6):
  FreePlanner            LLM writes the whole plan from operator descriptions (no KG grounding)
  SelfCritiqueVerifier   LLM reviews its own plan and returns a corrected plan (no policies)
  StringFeedbackRepairer violations flattened to plain error text; LLM rewrites the plan
                         (contrast with the KG Repairer consuming structured violations)
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .repairer import RepairResult

API_URL = "https://api.anthropic.com/v1/messages"


class AnthropicLLM:
    def __init__(self, model: str = "claude-sonnet-4-6", max_tokens: int = 2000):
        self.model = model
        self.max_tokens = max_tokens
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def complete(self, prompt: str, system: str | None = None) -> str:
        body = {"model": self.model, "max_tokens": self.max_tokens, "messages": [{"role": "user", "content": prompt}]}
        if system:
            body["system"] = system
        req = urllib.request.Request(API_URL, method="POST", data=json.dumps(body).encode(), headers={
            "content-type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01"})
        import time
        import urllib.error
        data = None
        for attempt in range(6):                       # retry 429 / 5xx / network errors with backoff
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 529) and attempt < 5:
                    time.sleep(min(60, 5 * 2 ** attempt))
                    continue
                raise RuntimeError(f"API error {e.code}: {e.read()[:300]!r}") from e
            except urllib.error.URLError:
                if attempt < 5:
                    time.sleep(min(60, 5 * 2 ** attempt))
                    continue
                raise
        self.calls += 1
        self.tokens_in += data.get("usage", {}).get("input_tokens", 0)
        self.tokens_out += data.get("usage", {}).get("output_tokens", 0)
        return "".join(b.get("text", "") for b in data["content"] if b["type"] == "text")


NEUTRAL_SYSTEM = "You are a careful assistant. Follow the requested output format exactly."


class ClaudeCLILLM:
    """Claude Code CLI in print mode as an LLM backend.

    Each call runs  claude -p --output-format json --tools "" --system-prompt <system> ...  with the prompt on
    stdin, in an empty temporary directory (so no project CLAUDE.md, hooks or .mcp.json are picked up), with no
    tools, one turn and no saved session. Authentication is whatever `claude` is logged in with on this machine.
    Flags: https://code.claude.com/docs/en/cli-reference  Print mode: https://code.claude.com/docs/en/headless
    """

    TRANSIENT = ("rate limit", "rate_limit", "overloaded", "529", "500", "502", "503", "timed out", "timeout",
                 "econnreset", "network", "api_retry")

    def __init__(self, model: str = "sonnet", cli: str | None = None, timeout: int = 300, max_retries: int = 5,
                 effort: str | None = None, extra_args: tuple = (), backoff: float = 5.0):
        self.model = model
        self.backoff = backoff
        self.cli = cli or os.environ.get("RSPKG_CLAUDE_BIN") or shutil.which("claude") or "claude"
        self.timeout = timeout
        self.max_retries = max_retries
        self.effort = effort
        self.extra_args = list(extra_args)
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd = 0.0          # client-side estimate reported by Claude Code (not a bill)
        self.seconds = 0.0
        self.models_seen: set = set()  # exact model ids reported back by Claude Code (modelUsage keys)
        self._cwd = tempfile.mkdtemp(prefix="rspkg_claude_")

    def command(self, system: str | None) -> list[str]:
        cmd = [self.cli, "-p", "--output-format", "json", "--tools", "", "--max-turns", "1",
               "--no-session-persistence", "--strict-mcp-config",
               "--system-prompt", system or NEUTRAL_SYSTEM]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        return cmd + self.extra_args

    @staticmethod
    def parse(stdout: str) -> dict:
        data = json.loads(stdout)
        if isinstance(data, list):                       # some versions/flags emit the whole message list
            data = next((m for m in reversed(data) if isinstance(m, dict) and m.get("type") == "result"), data[-1])
        return data

    def complete(self, prompt: str, system: str | None = None) -> str:
        last = ""
        for attempt in range(self.max_retries + 1):
            t0 = time.time()
            try:
                p = subprocess.run(self.command(system), input=prompt, text=True, capture_output=True,
                                   timeout=self.timeout, cwd=self._cwd, encoding="utf-8")
            except subprocess.TimeoutExpired:
                last = f"timeout after {self.timeout}s"
                time.sleep(min(60, self.backoff * 2 ** attempt))
                continue
            except FileNotFoundError as e:
                raise RuntimeError(f"Claude Code CLI not found ({self.cli}). Install it and run `claude` once to "
                                   f"log in, or set RSPKG_CLAUDE_BIN.") from e
            self.seconds += time.time() - t0
            try:
                data = self.parse(p.stdout)
            except (json.JSONDecodeError, IndexError):
                data = {"is_error": True, "result": (p.stdout or "")[-400:] + (p.stderr or "")[-400:]}
            if p.returncode == 0 and not data.get("is_error") and data.get("subtype", "success") == "success":
                u = data.get("usage") or {}
                self.calls += 1
                self.tokens_in += (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                                   + u.get("cache_read_input_tokens", 0))
                self.tokens_out += u.get("output_tokens", 0)
                self.cost_usd += float(data.get("total_cost_usd") or 0.0)
                self.models_seen.update((data.get("modelUsage") or {}).keys())
                return data.get("result") or ""
            last = str(data.get("result") or data.get("subtype") or p.stderr)[:400]
            if not any(k in last.lower() for k in self.TRANSIENT) or attempt == self.max_retries:
                break
            time.sleep(min(90, self.backoff * 2 ** attempt))
        raise RuntimeError(f"claude -p failed: {last}")


class OpenAICompatLLM:
    """Any OpenAI-compatible chat endpoint, e.g. Ollama: base_url=http://localhost:11434/v1, model=qwen2.5:14b."""

    def __init__(self, model: str, base_url: str | None = None, max_tokens: int = 2000, timeout: int = 300):
        self.model = model
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "http://localhost:11434/v1").rstrip("/")
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.calls = self.tokens_in = self.tokens_out = 0

    def complete(self, prompt: str, system: str | None = None) -> str:
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body = {"model": self.model, "messages": msgs, "max_tokens": self.max_tokens, "temperature": 0}
        headers = {"content-type": "application/json"}
        if os.environ.get("OPENAI_API_KEY"):
            headers["authorization"] = "Bearer " + os.environ["OPENAI_API_KEY"]
        req = urllib.request.Request(self.base_url + "/chat/completions", method="POST",
                                     data=json.dumps(body).encode(), headers=headers)
        for attempt in range(6):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read())
                break
            except (urllib.error.HTTPError, urllib.error.URLError) as e:
                if attempt == 5 or (isinstance(e, urllib.error.HTTPError) and e.code not in (429, 500, 502, 503)):
                    raise
                time.sleep(min(60, 5 * 2 ** attempt))
        self.calls += 1
        u = data.get("usage") or {}
        self.tokens_in += u.get("prompt_tokens", 0)
        self.tokens_out += u.get("completion_tokens", 0)
        return data["choices"][0]["message"]["content"] or ""


class CachedLLM:
    """JSONL response cache keyed by (backend, model, system, prompt). Hits cost nothing and are counted apart.
    Set `sample` (e.g. to the seed) to add it to the key, so equal prompts get an independent reply per sample."""

    def __init__(self, llm, path: str | Path, tag: str):
        self.llm, self.path, self.tag = llm, Path(path), tag
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cache = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.cache[rec["key"]] = rec["reply"]
        self.hits = 0
        self.sample = None                     # None keeps the original key, so older cache files stay valid

    def __getattr__(self, k):                  # calls / tokens_in / tokens_out / cost_usd of the wrapped client
        return getattr(self.llm, k)

    def key(self, prompt: str, system: str | None = None) -> str:
        parts = [self.tag, system, prompt] + ([] if self.sample is None else [self.sample])
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def store(self, prompt: str, reply: str, system: str | None = None) -> None:
        key = self.key(prompt, system)
        self.cache[key] = reply
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "tag": self.tag, "reply": reply}, ensure_ascii=False) + "\n")

    def complete(self, prompt: str, system: str | None = None) -> str:
        key = self.key(prompt, system)
        if key in self.cache:
            self.hits += 1
            return self.cache[key]
        reply = self.llm.complete(prompt, system=system)
        self.store(prompt, reply, system)
        return reply


class ReplayLLM:
    """Replays a CachedLLM file without calling any model. A prompt not in the cache returns an empty
    reply (which the negotiator records as a fallback to the Rego decision) and is counted in `misses`."""

    def __init__(self, path: str | Path, tag: str):
        self.tag, self.cache = tag, {}
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                self.cache[rec["key"]] = rec["reply"]
        self.calls = self.hits = self.misses = 0
        self.tokens_in = self.tokens_out = 0

    def complete(self, prompt: str, system: str | None = None) -> str:
        self.calls += 1
        key = hashlib.sha256(json.dumps([self.tag, system, prompt]).encode()).hexdigest()
        if key in self.cache:
            self.hits += 1
            return self.cache[key]
        self.misses += 1
        return ""


def make_llm(backend: str, model: str | None = None, cache: str | Path | None = None, **kw):
    if backend == "claude-cli":
        llm = ClaudeCLILLM(model=model or "sonnet", **kw)
    elif backend == "anthropic":
        llm = AnthropicLLM(model=model or "claude-sonnet-4-6", **kw)
    elif backend == "openai":
        llm = OpenAICompatLLM(model=model or "qwen2.5:14b", **kw)
    else:
        raise ValueError(f"unknown LLM backend {backend!r}")
    return CachedLLM(llm, cache, f"{backend}:{getattr(llm, 'model', '')}") if cache else llm


def usage(llm) -> dict:
    out = {k: getattr(llm, k, None) for k in ("calls", "tokens_in", "tokens_out", "cost_usd", "seconds", "hits", "misses")
           if getattr(llm, k, None) is not None}
    if getattr(llm, "models_seen", None):
        out["models"] = sorted(llm.models_seen)
    for k in ("cost_usd", "seconds"):
        if k in out:
            out[k] = round(out[k], 4)
    return out


class ScriptedLLM:
    """Deterministic stand-in: returns canned replies in order (for tests and dry runs)."""

    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.calls = 0
        self.prompts: list[str] = []

    def complete(self, prompt: str, system: str | None = None) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else "{}"


def extract_json(text: str):
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    raw = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1]
    return json.loads(raw)


PLAN_FORMAT = ('Return ONLY JSON: {"goal": "<goal>", "steps": [{"id": "s1", "operator": "<operator>", '
               '"inputs": ["src:<source>" or "<earlier step id>"], "params": {...}}]}')


def operator_catalog(kg) -> str:
    return "\n".join(f"- {o}: {d['description']} params={json.dumps(d.get('params', {}))}"
                     for o, d in kg.operators.items())


def source_brief(sources: dict, extra: tuple = ()) -> str:
    """Source metadata as an LLM sees it. `extra` adds fields; without it prompts (and their cache keys) stay as they were."""
    keep = ("type", "sensor", "level", "date", "crs", "bands", "resolution_m", "scaled", "cloud_masked", *extra)
    return json.dumps({n: {k: m.get(k) for k in keep if k in m} for n, m in sources.items()}, ensure_ascii=False)


class FreePlanner:
    name = "free_llm"

    def __init__(self, kg, llm, extra_meta: tuple = ()):
        self.kg, self.llm, self.extra_meta = kg, llm, extra_meta

    def plan(self, task: dict) -> dict:
        prompt = (f"Plan a remote sensing workflow.\nRequest: {task.get('query', task['goal'])}\n"
                  f"Goal product: {task['goal']}\nParameters: {json.dumps(task.get('params', {}))}\n"
                  f"Available sources: {source_brief(task['sources'], self.extra_meta)}\nOperators:\n{operator_catalog(self.kg)}\n"
                  + PLAN_FORMAT)
        plan = extract_json(self.llm.complete(prompt))
        plan.setdefault("goal", task["goal"])
        return plan


class SelfCritiqueVerifier:
    name = "self_critique"

    def __init__(self, kg, llm):
        self.kg, self.llm = kg, llm

    def review(self, plan: dict, sources: dict) -> dict:
        prompt = ("Review this remote sensing plan for physical or semantic errors (coordinate systems, "
                  "band availability and resolution, radiometric scaling, cloud masking, units, index choice, "
                  "parameter ranges). If it is correct, return it unchanged; otherwise return a corrected plan.\n"
                  f"Sources: {source_brief(sources)}\nOperators:\n{operator_catalog(self.kg)}\n"
                  f"Plan: {json.dumps(plan)}\n" + PLAN_FORMAT)
        return extract_json(self.llm.complete(prompt))


class StringFeedbackRepairer:
    """External repairer for the orchestrator: sees only flattened error text."""
    name = "string_feedback"

    def __init__(self, kg, llm):
        self.kg, self.llm = kg, llm

    def repair(self, plan, sources, violations, catalog=None, static_input=None) -> RepairResult:
        from .orchestrator import violations_to_text
        prompt = (f"The following plan failed verification:\n{json.dumps(plan)}\nErrors:\n{violations_to_text(violations)}\n"
                  f"Sources: {source_brief(sources)}\nAlternative acquisitions: {source_brief(catalog or {})}\n"
                  f"Operators:\n{operator_catalog(self.kg)}\nFix the plan. " + PLAN_FORMAT)
        try:
            new = extract_json(self.llm.complete(prompt))
        except (ValueError, json.JSONDecodeError):
            return RepairResult(plan=copy.deepcopy(plan), sources=copy.deepcopy(sources))
        srcs = copy.deepcopy(sources)
        for s in new.get("steps", []):
            for r in s.get("inputs", []):
                if r.startswith("src:") and r[4:] not in srcs and r[4:] in (catalog or {}):
                    srcs[r[4:]] = copy.deepcopy(catalog[r[4:]])
        changed = new.get("steps") != plan.get("steps")
        return RepairResult(plan=new, sources=srcs, edits=[{"action": "llm_rewrite"}] if changed else [])
