# LLM repair of runtime and two-fault tasks

Protocol: `protocol.md` (committed before any model call). Run 2026-12-29 at 3fe381f with `claude-haiku-5-5` and `claude-sonnet-5-6`; rows: `rows.json`; made with `scripts/run_llm_repair.py`.

| repairer | told | n | correct | wrong, no signal | wrong, warning | stopped | runtime faults correct (3) |
|---|---|---|---|---|---|---|---|
| graph repair | - | 41 | 35 | 0 | 1 | 5 | 3 |
| Haiku | that a check failed | 41 | 12 | 0 | 0 | 29 | 0 |
| Haiku | step and failed rule | 41 | 28 | **7** | 1 | 5 | 2 |
| Haiku | whole violation | 41 | 28 | **2** | 0 | 11 | 2 |
| Sonnet | that a check failed | 41 | 6 | 0 | 0 | 35 | 0 |
| Sonnet | step and failed rule | 41 | 35 | 0 | 0 | 6 | 3 |
| Sonnet | whole violation | 41 | 27 | 0 | 0 | 14 | 2 |

- **The name of the failed rule matters.** Every task solved without it was also solved with it (Haiku +16, Sonnet +29).
- **The whole violation does not help further.** For an already-scaled input its stored repair corrects the source metadata, which a returned plan cannot do (the limit fixed in the protocol).
- **All nine unsignalled wrong answers are Haiku on an already-scaled input.** It puts `restore_boa_offset` before the scaling step; the reflectances then look plausible, every check passes, and the area is 7.5 to 8 times too large.
  The graph forbids that step on scaled input, but the metadata wrongly says the input is unscaled, and no runtime rule tests the step's output. The graph was not changed after seeing this.

## Read with care
- One seed and one sample per task; the two-fault tasks share ten fault components, so they are not independent.
- **The runner was started twice.** Tasks run in parallel, so equal prompts were sometimes sent twice (37 of 484 stored prompts have two replies; the last one counts). The second start therefore met three new prompts,
  asked them, and wrote the rows reported here; the rows of the first start were overwritten.
- **Replay on Linux:** 245 of 287 rows were run again from the stored replies with the same outcome and score. In the other 42 a prompt differs between computers, so no stored reply matches; for the 6 of them that ended in an answer,
  the stored final plan was run again and gave the same outcome and score. The other 36 ended stopped and were not replayed.
