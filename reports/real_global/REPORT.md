# Held-out windows outside Korea (H-K) and re-analyses

Protocol: `protocol.md` (committed before the scene catalogue was searched). Windows: `windows.json`. Rows: `expert_rows.json`. Made with `scripts/run_global.py`.
Graph, tools and policies: commit 68b6514, unchanged. The first table is for expert (author-written) plans; LLM plans follow in their own section.

| faulty runs | n | correct | wrong, no signal | wrong, warning | stopped |
|---|---|---|---|---|---|
| no checks, reference >= 1 ha (headline) | 97 | 3 | 86 | 0 | 8 |
| static only | 97 | 0 | 21 | 0 | 76 |
| runtime only | 97 | 3 | 41 | 7 | 46 |
| full checks and repair | 97 | 87 | 0 | 0 | 10 |
| no checks, reference < 1 ha (window J, loss 0.11 ha) | 10 | 0 | 10 | 0 | 0 |
| full checks and repair | 10 | 8 | 0 | 0 | 2 |

All 14 clean tasks were correct and raised no alarm. Stops: the out-of-range threshold (every window) and the CRS mismatch (J, K).
Without `C_resampling_stable` (`without_stop_rule.json`) the J areas would be 13 % and 9 % off; the two K areas would be right (-4.8 %, +1.5 %), so those two stops are needless.

## LLM plans (amendment 1)

Run 2026-12-29 at commit 34989aa: 144 calls, none failed; `claude-haiku-5-5` and `claude-sonnet-5-6`, 3 samples each. Rows: `llm_rows.json`, `llm_run.json`.
Made with `scripts/run_global_llm.py`; graph, tools and policies unchanged.

| runs | checks | n | correct | wrong, no signal | wrong, warning | stopped |
|---|---|---|---|---|---|---|
| faulty, reference >= 1 ha (headline) | none | 156 | 77 | 71 | 0 | 8 |
| | full | 156 | 148 | **6** | 0 | 2 |
| no fault injected, reference >= 1 ha | none | 18 | 18 | 0 | 0 | 0 |
| | full | 18 | 18 | 0 | 0 | 0 |
| faulty, reference < 1 ha (window J) | none | 36 | 0 | 34 | 0 | 2 |
| | full | 36 | 30 | 0 | 0 | 6 |
| no fault injected, reference < 1 ha (window J) | none | 6 | 0 | 6 | 0 | 0 |
| | full | 6 | 6 | 0 | 0 | 0 |

- **Full checks let six wrong answers through without a signal.** All are the CRS mismatch on window K, in every sample of both models: 57.94 ha against 54.76 ha (+5.8 %, tolerance 5 %).
  The plans reproject t2 and later align its index to the reference grid, so the data are resampled twice. `C_resampling_stable` compares bilinear with nearest and measures 4.48 %, under its 5 % limit.
  The author plan aligns once; the rule stops it there although its area would be 1.5 % off (`without_stop_rule.json`). The rule and its limit were not changed after seeing this.
- The two headline stops are one CRS mismatch on I and one missing NIR band on J, both Haiku.
- None of the 216 plans masked water; on the lake window J all 6 runs without a fault are wrong without checks.
- **Replay:** all 432 rows were run again on Linux from the stored plans and separately downloaded scenes; status, outcome, score, conditions and warnings are identical.

## Read with care
- **K is not cropland.** Looking at the scenes after the run showed that the fixed centre (Pergamino) falls on the edge of the town, with fields around it. The window was kept, as the protocol says.
- K's partly cloudy scene (t2m) has 0.1 % bad pixels, so "no mask, cloudy" does no harm there; H's t2c looks partly cloudy (81 % bad, shadows included).
- H-K test new places, not new kinds of fault. The sites were chosen by the AI assistant.
- No independent map was compared for the fires H and I.

## Re-analyses (`scripts/run_reanalysis.py`, `reanalysis.json`)
- **Smallest scored area:** leaving out area references under 1 ha changes D-G to 98 author-plan runs (86 silent without checks; 90 correct, 8 stopped with them)
  and 162 LLM runs (65 silent; 156 correct, 6 stopped). A-C are unchanged.
- **LLM plans with no fault injected**, without checks: silent in 12 of 18 runs on A-C, 0 of 18 on D, E, G (16 correct, 2 stopped), 6 of 6 on F (4-pixel reference). With checks all 42 are correct.

## Reproduction on Linux (Python 3.13, OPA 1.4.2)
Tests: 211 passed, 2 skipped. RS-Fault: 870 of 870 outcomes equal the stored ones. Windows D-G from fresh downloads: 605 of 605 equal, scores included.
