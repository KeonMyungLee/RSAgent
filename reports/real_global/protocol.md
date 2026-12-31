# Held-out windows outside Korea (H-K): protocol

Written 2026-12-27 22:13 KST, before the scene catalogue was searched for any of these sites and before any pixel was read.

**Why:** windows A-G all lie in UTM 52N. These four test the same frozen rules on other continents, UTM zones and the southern hemisphere.

**Frozen:** graph, tools, policies and schema as in commit 68b6514 (55 conditions; sha256 of the tracked files in kg, rspkg, policies, schema: 3ace448ab4c938cb).
No rule, threshold or tool is changed after seeing results. If a bug is found, the frozen result stays the headline.
The sites were chosen by the AI assistant (Claude) that ran the experiment, from general knowledge of the events and places.

| window | site (lon, lat) | UTM | t1 period | t2 period | placement |
|---|---|---|---|---|---|
| H | Palisades wildfire, California, Jan 2025 (-118.57, 34.08) | 11N | 2024-12-01..2025-01-06 | 2025-01-12..2025-03-31 | burn share closest to 40 % |
| I | Dadia wildfire, Greece, Aug 2023 (26.10, 41.05) | 35N | 2023-07-01..2023-08-18 | 2023-09-05..2023-10-31 | burn share closest to 40 % |
| J | Lake Eildon, Australia (146.00, -37.20) | 55S | 2023-11-15..2024-01-15 | 2024-03-15..2024-05-31 | water share closest to 20 % |
| K | cropland near Pergamino, Argentina (-60.60, -33.90) | 20S | 2024-01-15..2024-02-29 | 2024-04-15..2024-06-15 | fixed centre |

Tile: the MGRS 100 km square that holds the site centre. Everything else follows the D-G protocol with its amendment 1 (scripts/pick_holdout.py):
3.2 km windows, 1.6 km search grid in a 19.2 km box, 95 % valid and clear for placement, scene roles by share of bad SCL classes, one item per date, offset flag
true, full coverage. Water tasks run if SCL water covers at least 5 % of t1.

Two rules are new and fixed now:
1. **Smallest scored area.** Area tasks whose reference area is below 1 ha (100 pixels of 10 m) are reported apart and not counted in the headline, because the 5 %
   tolerance is then under 5 pixels. (Window F has a 4-pixel loss reference; the same rule is applied to A-G afterwards, as a re-analysis.)
2. **Cloudy acquisition.** The fault R2 needs a cloudy scene: if the t2c scene has less than 40 % bad pixels, R2 is not run on that window and this is reported.

F01 (CRS mismatch) reprojects t2 to the UTM zone west of the window's own, as 52N to 51N before.
If a role cannot be filled the window is dropped and reported as dropped.

**Runs:** expert plans, all tasks, five configurations. No LLM plans (no LLM is called from this environment).
**Scoring:** as before: area within 5 %, maps IoU >= 0.8, against the author-written clean plan on the data a correct workflow should use.
**Headline:** correct, wrong with no signal, wrong with a warning, stopped; per window; full checks against none. All windows are reported.

## Amendment 1: LLM plans on H-K

Written 2026-12-28 05:39 KST, after the author-plan results on H-K were known and before any LLM was asked for a plan on these windows.
(The runner was tested with a stand-in program that returns one fixed plan; no model was called.)

- **Plans:** Claude Haiku and Sonnet through `claude -p`, no tools, one turn, 3 independent samples; the loss tasks; prompt, planner and scoring as on D-G.
  36 tasks x 6 = 216 plans from 24 distinct prompts, 144 calls. Exact model ids and dates are stored in `llm_run.json`.
- **Configurations:** no checks, full checks. Graph, tools and policies stay frozen as above.
- **Headline:** faulty runs with a reference of at least 1 ha (156), then runs with no fault injected (18), then the runs under 1 ha (window J: 36 and 6).
- **No plan:** a reply that is not a usable plan counts as its own outcome and is not asked again. Only calls that fail (network, limits) are repeated.
- One run. All windows, both models and any wrong answer are reported, whatever the result.
