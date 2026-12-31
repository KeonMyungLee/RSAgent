# RS-PKG demo

KG: 17 operators, 55 conditions, 45 edges

## Injected static faults (found before execution)

| fault | violated condition | step | repair hint from the graph |
| --- | --- | --- | --- |
| F01 crs mismatch | C_same_crs | s7 | insert align_to_reference or reproject before raster_difference/temporal_median_composite |
| F02 missing NIR band | C_bands_ndvi | s3 | select a product providing red (B4) and NIR (B8) |
| F03 mixed resolution | C_res_nbr | s3, s6 | insert resample_to_10m before compute_nbr |
| F04 no mask (branch 1) | C_same_mask, C_same_mask_buffer, G_shore_buffer, G_water_masked, P_mask_before_index | s3, s7, s9 | insert mask_clouds_scl before compute_nbr/compute_nd/compute_ndbi/compute_ndvi/compute_ndwi |
| F05 no mask (branch 2) | C_same_mask, C_same_mask_buffer, P_mask_before_index | s6, s7 | insert mask_clouds_scl before compute_nbr/compute_nd/compute_ndbi/compute_ndvi/compute_ndwi |
| F06 double scaling | C_not_scaled | x | remove the duplicate scale_reflectance step (input is already reflectance) |
| F07 area in degrees | C_projected_crs | s9 | give the CRS of the scenes if it is missing; if it is geographic or Web Mercator, insert reproject before zonal_change_area |
| F08 NDVI for water | C_index_is_ndwi | s4 | compute NDWI for water mapping |
| F09 threshold range | C_t_change | s8 | set t within [0.0, 2.0] |
| F10 goal mismatch | G_burn_index, G_dir_loss | s8 | include compute_nbr in the plan to realize the goal |
| F11 same date | C_distinct_dates | s7 | choose two acquisitions from different dates |
| F12 index mismatch | C_same_index | s7 | difference only rasters of the same index |
| F13 type error | T_input_type | y | feed the operator a data type it consumes (see RS-PKG consumes edges) |

## Effect of silent errors (without and with checks)

True vegetation loss: 25,600 m² (16×16 pixels × 100 m²)

| case | area without checks | error | with checks |
| --- | --- | --- | --- |
| no fault | 25,600 m² | +0% | passed |
| R1 input already scaled | 179,200 m² | +600% | found at run time: C_reflectance_nonneg@s2, C_reflectance_plausible@s2 |
| R3 grid offset of 20 m (same CRS) | 38,400 m² | +50% | found at run time: C_same_grid@s7 |
| F04 no cloud mask (60% cloud) | 99,600 m² | +289% | blocked before execution: C_same_mask, C_same_mask_buffer, P_mask_before_index |
| F07 area computed in a geographic CRS | 2.745e-06 deg² | -100% | blocked before execution: C_projected_crs |
