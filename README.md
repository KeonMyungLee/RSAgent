# RSAgent

Large language model (LLM) agents that chain remote sensing tools can finish without any error and still return a wrong result: a *silent error*.
RSAgent describes each processing operator by a contract (inputs, preconditions, effects) in one knowledge graph, RS-PKG. From that graph it derives

- **plans**: chains of operators along matching data types,
- **checks**: [Open Policy Agent](https://www.openpolicyagent.org/) (Rego) rules on the plan before it runs and on every output after it,
- **repairs**: a violation report names the operators that can make the broken condition true.

This repository holds the core code and the main results of the study *Catching and Repairing Silent Errors in Remote Sensing Agents with
Knowledge-Graph Operator Contracts* (Chan-Sik Han and Keon Myung Lee, manuscript for IGARSS 2027).
The [rspkg](https://github.com/KeonMyungLee/rspkg) repository has all experiments, including those left out here.

**Read with care.** The 55 conditions are the authors' own and have not been reviewed by independent experts. A passed check means that a plan
meets the rules in the graph, not that its result is scientifically correct. The graph covers change detection with Sentinel-2 L2A only.

## Main results

| faulty runs on eight held-out Sentinel-2 windows | n | correct | stopped | silently wrong |
|---|---|---|---|---|
| author-written plans, no checks | 195 | 8 | 15 | 172 |
| author-written plans, checks and repair | 195 | 177 | 18 | 0 |
| plans by two LLMs, no checks | 282 | 162 | 18 | 102 |
| plans by two LLMs, checks and repair | 282 | 268 | 8 | 6 |

Area tasks with a reference under 1 ha are left out. The LLM rows also leave out one fault that the prompt did not reveal; with it, 136 of 318 runs
are silently wrong without checks and 6 with them.

| correct repairs of 41 synthetic tasks | told only that a check failed | told the step and the rule |
|---|---|---|
| Claude Haiku | 12 | 28 |
| Claude Sonnet | 6 | 35 |
| the graph, without an LLM | | 35 |

**Limits.** The checks miss any error for which the graph has no condition. One missing condition let 14 of 18 fault-free runs of one LLM pass
every check with a wrong area. Of five silent fault types written after the graph was first frozen, two were repaired by that graph.

Recount all of these from the stored rows (plain Python, nothing to install):

```bash
python scripts/summarize_results.py --check
```

## Install

Python 3.10 or later and OPA 1.x (tested with 1.4.2).

```bash
git clone https://github.com/KeonMyungLee/RSAgent.git && cd RSAgent
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"

# OPA: put the binary at ./opa, or set OPA_BIN to its path
#   macOS (Apple silicon): opa_darwin_arm64_static    macOS (Intel): opa_darwin_amd64
#   Linux (x86-64):        opa_linux_amd64_static     Linux (ARM):   opa_linux_arm64_static
curl -L -o opa https://github.com/open-policy-agent/opa/releases/download/v1.4.2/opa_darwin_arm64_static && chmod +x opa

python -m pytest -q
python demo/run_demo.py        # injected faults, with and without checks
```

## Run the experiments

| experiment | command | needs |
|---|---|---|
| compile the graph to policies | `python scripts/build.py` | OPA |
| RS-Fault, 145 synthetic tasks | `python scripts/run_rsfault.py` | OPA |
| fault types written later | `python scripts/run_unseen.py` | OPA |
| author plans, windows D-G | `python scripts/run_real.py --aois D E F G --out reports/rerun_DG` | downloads scenes |
| author plans, windows H-K | `python scripts/run_global.py run` | downloads scenes |
| LLM plans, windows D-G | `python scripts/run_real_llm.py --aois D E F G --out reports/rerun_llm_DG` | scenes; `claude` logged in |
| LLM plans, windows H-K | `python scripts/run_global_llm.py` | scenes; `claude` logged in |
| LLM plans shown the offset field | `python scripts/run_offset_prompt.py` | scenes; `claude` logged in |
| LLM repair | `python scripts/run_llm_repair.py` | OPA; `claude` logged in |

Some scripts overwrite the stored results; use `git diff` to compare. LLM scripts first use the replies saved in `reports/llm_cache/`.
A missing reply starts a new, possibly paid, call; `--count` shows how many calls are needed without making any.

## Layout

| path | content |
|---|---|
| `kg/sentinel2_optical.yaml` | the graph: 17 operators, 55 conditions (44 static, 11 runtime) |
| `rspkg/` | compiler, planner, executor, repairer, LLM planner, benchmark |
| `policies/`, `policies_dd/` | generated Rego and a data-driven counterpart (do not edit by hand) |
| `scripts/`, `tests/`, `demo/` | experiments, tests, a small demonstration |
| `benchmarks/RS-Fault_CARD.md` | benchmark card |
| `reports/real_holdout/`, `reports/real_global/` | protocols, windows and rows for D-G and H-K |
| `reports/llm_repair/`, `reports/offset_prompt/` | protocols, rows and reports |
| `reports/paper_numbers/` | RS-Fault, later fault types (`unseen_frozen.json`: first frozen graph; `unseen.json`: final graph), LLM plans on D-G |

Reports and protocols were written during development. Some name commits of a private repository, or scripts and files that are only in `rspkg`.

## Data

Synthetic scenes are generated from a seed. Real scenes are not included; the scripts download Copernicus Sentinel-2 L2A data from Earth Search.

## Use of AI

Claude (Anthropic) wrote much of the code and this documentation, chose the sites of windows H-K and wrote their protocol, planned the LLM-repair
experiment, and ran experiments.

## License and citation

[MIT](LICENSE) for the code, the graph, the benchmark and the results. The scenes keep the terms of their provider. To cite, see [CITATION.cff](CITATION.cff).
