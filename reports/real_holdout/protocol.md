# Held-out real windows D-G: protocol

Written 2026-12-26 14:02 KST, before any window was chosen and before any loss, burn or plan result was computed.
Only tile lists, scene dates, tile cloud cover and offset flags had been looked at.

**Frozen:** graph, tools, policies and schema as in commit 8fb3474 (sha256 of the tracked files in kg, rspkg, policies, schema: 56f9bba52c418932).
No rule, threshold or tool is changed after seeing results. If a bug is found, the frozen result stays the headline.

| window | site | tile | t1 period | t2 period | placement |
|---|---|---|---|---|---|
| D | Sancheong wildfire (Mar 2025) | 52SCE | 2025-03-01..03-20 | 2025-04-01..05-31 | burn share closest to 40 % |
| E | Hongseong wildfire (Apr 2023) | 52SCF or 52SBF | 2023-03-01..04-01 | 2023-04-08..05-31 | burn share closest to 40 % |
| F | Soyang Lake | 52SCH | 2024-05-15..06-30 | 2024-09-15..11-10 | water share closest to 20 % |
| G | Gimje rice plain | 52SCE | 2024-05-15..06-30 | 2024-09-15..11-10 | fixed centre 126.85 E, 35.80 N |

Window: 3.2 km. Search: 1.6 km grid in a 19.2 km box around the site centre (D 127.83 E 35.25 N, E 126.50 E 36.55 N, F 127.90 E 37.97 N).
Burn share: dNBR > 0.27 outside SCL water, between the two scenes with the lowest tile cloud cover. Water share: SCL 6 in the clearest t1 scene.
A window is a candidate only if at least 95 % of it is valid and free of cloud, shadow and snow in the scenes used for placement.

Scenes, by share of SCL 0, 1, 3, 8, 9, 10, 11 in the window, one item per date, full coverage, offset flag true (window B showed a false flag
can be wrong): t1 and t1b are the clearest two of the t1 period, t2 and t2b of the t2 period; of the remaining t2 scenes, t2m is closest to 40 %
and t2c closest to 70 %. Water tasks (C2, C3, F08, F13, F14) run if SCL water covers at least 5 % of t1.
If a role cannot be filled the window is dropped and reported as dropped.

**Runs:** expert plans, all tasks, five configs; LLM plans (Haiku, Sonnet; 3 independent samples) on the loss tasks, no_verify and full.
**Scoring:** as before: area within 5 %, maps IoU >= 0.8, against the expert plan on the data a correct workflow should use.
**Headline:** correct, silent error, wrong after repair and stopped, per window, with full verification against none. All windows are reported.

## Amendment 1 (2026-12-26 14:08 KST)

Window E was dropped at first: the placement scene, picked by tile cloud cover, lay at the edge of the swath and held no data at the site.
Placement scenes must now fully cover the 3.2 km window at the site centre. This was changed after the expert-plan results of D, F and G were
known, but before any result for E and before any LLM plan. D, F and G keep their windows and scenes under the amended rule (checked).
