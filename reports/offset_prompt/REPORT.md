# LLM plans that are shown the BOA offset field

Protocol: `protocol.md` (committed before any model call). Run 2026-12-30 at baa0117 with `claude-haiku-5-5` and `claude-sonnet-5-6`: 96 calls, none failed. Rows: `rows.json`; made with `scripts/run_offset_prompt.py`.

Runs with a reference of at least 1 ha; "silent" is a wrong answer with no signal.

| task | field | model | n | silent, no checks | silent, full checks |
|---|---|---|---|---|---|
| values read as native (X1) | not shown | both | 36 | 34 | 0 |
| | shown | Haiku | 18 | 3 | 0 |
| | shown | Sonnet | 18 | 0 | 0 |
| no fault (C0) | not shown | both | 36 | 0 | 0 |
| | shown | Haiku | 18 | **14** | **14** |
| | shown | Sonnet | 18 | 0 | 0 |

- **The X1 result was a matter of the prompt.** By the reading fixed in the protocol, the totals for held-out LLM plans are given without it: 102 instead of 136 silent, of 282 instead of 318 runs (with checks 6).
- **Showing the field made Haiku's fault-free plans worse, and the checks did not notice.** All 14 wrong plans put `restore_boa_offset` on both dates of scenes marked `native`; none of the four correct ones does.
  The area is 25 to 52 % too small. On F and J (reference under 1 ha) 5 of 6 fault-free Haiku runs fail in the same way with full checks.
- **Missing condition:** `restore_boa_offset` requires unscaled data (`C_not_scaled`), but not `boa_offset: applied`. The wrong Haiku repairs of `reports/llm_repair` use the same step on scenes marked `native`.
  No rule was changed after seeing this; a new condition should be tested on new windows.
- **Replay on Linux:** all 192 rows were run again from the stored replies and separately downloaded scenes; outcome, status, score, conditions and warnings are identical.
- One run; Haiku's 18 fault-free runs are six tasks with three samples each.
