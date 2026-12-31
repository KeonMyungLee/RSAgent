# LLM repair of runtime and two-fault tasks: protocol

Written 2026-12-29 (KST), before any model was asked. The runner was tested with a stand-in program that returns the plan unchanged.

**Why:** the stored LLM-repair comparison covers 17 single static faults only. This one covers what it left out, and separates *who repairs* from *what the violation says*.

- **Tasks (41):** the 3 runtime fault types of RS-Fault (scaled input, cloudy scene, 20 m grid offset) and all 38 two-fault combinations of RS-Fault-C, seed 1.
- **Repairers:** Claude Haiku and Sonnet through `claude -p`, no tools, one turn; graph repair on the same tasks for comparison.
- **Feedback, the only thing that differs between the LLM arms:**
  `full` the violation as the checker emits it (rule, step, observed value, hint, enablers, stored repair); `name` the step and the name of the failed rule (the text of the earlier comparison);
  `none` "A check failed."
- **Loop:** the same static and runtime checks, round limits and stop on a repeated plan as graph repair. 41 x 2 x 3 = 246 runs, one sample each.
- **Limit fixed now:** an LLM returns a plan; it cannot correct source metadata as graph repair can, only work around it (for example by leaving out the scaling step).
- **Outcomes:** correct (area within 5 %, IoU >= 0.8), wrong with no signal, wrong with a warning, stopped (including a reply that is not a usable plan).
- **Headline:** correct and wrong with no signal, per arm, for runtime and two-fault tasks, both models. Everything is reported, whatever the result.
- Only calls that fail (network, limits) are repeated.
