# LLM plans that are told the BOA offset field: protocol

Drafted by the AI assistant (Claude) on 2026-12-29 (KST), before any model was asked with this prompt. The runner was tested with stored and hand-made plans only.

**Why:** in the LLM-plan study on real windows, the fault "X1 COG values taken as native DN" gives scenes whose metadata say `boa_offset: applied`.
The static checker reads that field (`C_boa_native`), but `source_brief` leaves it out of the LLM's prompt. The 34 silent errors of this fault on D-K without
checks (of 136) therefore show what the LLM was not told, not what it cannot handle. This run shows the field to the LLM.

- **Change:** the prompt's source metadata carry one more field, `boa_offset` (`native` or `applied`). Everything else is as before: request, operator catalog,
  parameters, planner, scoring. The field's meaning is not explained beyond the operator catalog.
- **Tasks:** the loss task with X1, and the same task without a fault (control: the field must not make good plans worse), on the held-out windows D-K.
- **Plans:** Claude Haiku and Sonnet through `claude -p`, no tools, one turn, 3 samples: 48 X1 plans and 48 control plans, up to 96 calls. Model ids and dates go to `run.json`.
- **Configurations:** no checks, full checks. Graph, tools and policies unchanged.
- **Headline:** X1 runs with a reference of at least 1 ha (36): correct, wrong with no signal, wrong with a warning, stopped, next to the stored runs
  in which the field was not shown. Then the control runs, then references under 1 ha (F, J).
- **Reading fixed now:** if silent errors without checks fall to near none, the paper must say that this fault was a matter of the prompt and give the totals without it
  (102 instead of 136 silent, of 282 instead of 318 runs). If they stay, the claim that LLM plans miss this fault holds with the field shown.
- **No plan:** a reply that is not a usable plan counts as its own outcome and is not asked again. Only failed calls (network, limits) are repeated.
- One run. Everything is reported, whatever the result. The stored results stay in place.
- **Limit:** the stored runs were made earlier, so model and date may differ between the two; the model ids in the run files show this.
