# RS-Fault v1.0 — Benchmark Card

## Summary
RS-Fault measures whether a remote sensing agent (or its verifier) prevents **silent errors**:
workflows that execute without any exception but produce physically or semantically wrong
outputs. Each task pairs a processing plan with data; the fault lives either in the plan
(static) or in the data (runtime). Clean tasks measure false alarms.

## Current version
The current release has 29 task types × 5 seeds = 145 tasks: 7 clean types (35 tasks) and 22 fault types (110 tasks). Types added after v1.0 cover
date order, scaling, direction of change, water masking and related faults; `rspkg/rsfault.py` is the full list. The tables below describe v1.0.

## License
MIT, as the rest of the repository.

## Composition (v1.0)
| Family | Types | Examples |
| --- | --- | --- |
| Clean | 4 | vegetation-change area, burn scar, water map, water map with a band-bound operator |
| Static faults | 13 | CRS mismatch, missing band, mixed resolution, missing cloud mask, double scaling, area in a geographic CRS, wrong index for the goal, out-of-range threshold, duplicated acquisition, index mismatch, band swap, wrong band |
| Runtime faults | 3 | already-scaled input, cloudy acquisition, same-CRS grid offset |

Default release: 20 types × 5 seeds = 100 tasks. Two faults (band swap, wrong band) were
added because 15 and 18 of 26 model configurations committed them in Earth-Bench trajectories.

## Data
Synthetic Sentinel-2 L2A scenes (DN encoding with BOA_ADD_OFFSET = −1000, 10/20 m grids, SCL
layer, UTM 52N), generated deterministically from a seed (`rspkg/synth.py`). Land cover:
vegetation, bare soil, water pond, optional vegetation-loss block, optional cloud block.

## Ground truth and scoring
- Area goals: correct if |area − 25,600 m²| / 25,600 ≤ 5 %.
- Map goals: correct if IoU with the true change / water mask ≥ 0.8 on the 10 m grid.
- Outcomes per run: correct, silent_error (no error signal, wrong output), detected
  (run stopped with an error signal), wrong_after_repair.

## Intended use
Comparing verification and repair strategies for tool-using RS agents; ablations of static vs
runtime checks; testing whether repairs preserve correctness.

## Known limitations
- Synthetic scenes: spectra are idealised; some faults are harmless here but not in real data
  (e.g. using NDVI instead of NBR for a burn scar coincides with the vegetation-loss block).
- The 5 % area tolerance is strict for pipelines that must resample across UTM zones
  (the CRS-mismatch task keeps a 7–8 % residual after a valid repair).
- Single-sensor (Sentinel-2 optical). SAR and multi-sensor fusion are not covered.
