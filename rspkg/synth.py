"""Synthetic Sentinel-2 L2A scenes (DN-encoded, PB >= 04.00) for tests and fault injection.

Grid: 10 m bands 64x64 (640 m), 20 m bands 32x32, UTM zone 52N (EPSG:32652).
Land cover: vegetation (left), bare soil (right), a water pond; optional vegetation loss
block, vegetation gain block (half its area), cloud block (SCL = 9) and rising pond.
"""
from __future__ import annotations

import copy

import numpy as np
from affine import Affine

from .tools import Raster

# surface reflectance per class: B2 B3 B4 B8 B5 B6 B7 B8A B11 B12
REFL = {
    "veg":   dict(B2=0.03, B3=0.06, B4=0.04, B8=0.40, B5=0.10, B6=0.28, B7=0.34, B8A=0.38, B11=0.20, B12=0.10),
    "soil":  dict(B2=0.10, B3=0.14, B4=0.18, B8=0.24, B5=0.20, B6=0.22, B7=0.23, B8A=0.24, B11=0.32, B12=0.28),
    "water": dict(B2=0.05, B3=0.07, B4=0.04, B8=0.02, B5=0.03, B6=0.02, B7=0.02, B8A=0.02, B11=0.01, B12=0.01),
    # 90 % water, 10 % soil: a flooded 20 m shore pixel that the scene classification still calls soil
    "shore": dict(B2=0.055, B3=0.077, B4=0.054, B8=0.042, B5=0.047, B6=0.04, B7=0.041, B8A=0.042, B11=0.041, B12=0.037),
    "cloud": dict(B2=0.60, B3=0.60, B4=0.60, B8=0.62, B5=0.60, B6=0.61, B7=0.62, B8A=0.62, B11=0.45, B12=0.35),
}
SCL_CLASS = {"veg": 4, "soil": 5, "water": 6, "cloud": 9, "shore": 5}
BANDS_10 = ["B2", "B3", "B4", "B8"]
BANDS_20 = ["B5", "B6", "B7", "B8A", "B11", "B12"]
ORIGIN = (500000.0, 4000000.0)
CRS_UTM52 = "EPSG:32652"


def _landcover(n: int, veg_loss: bool, cloud_frac: float, veg_gain: bool = False,
               lake_rise: bool = False) -> np.ndarray:
    lc = np.full((n, n), "soil", dtype=object)
    lc[:, : n // 2] = "veg"
    if lake_rise:                       # the pond grows by 20 m, with 20 m of mixed shore around it
        k = n // 32
        lc[n // 8 - 2 * k: n // 4 + 2 * k, 5 * n // 8 - 2 * k: 7 * n // 8 + 2 * k] = "shore"
        lc[n // 8 - k: n // 4 + k, 5 * n // 8 - k: 7 * n // 8 + k] = "water"
    lc[n // 8: n // 4, 5 * n // 8: 7 * n // 8] = "water"
    if veg_loss:
        lc[n // 2: 3 * n // 4, n // 8: 3 * n // 8] = "soil"
    if veg_gain:
        lc[5 * n // 8: 7 * n // 8, 5 * n // 8: 3 * n // 4] = "veg"
    if cloud_frac > 0:
        k = int(round(n * np.sqrt(cloud_frac)))
        lc[n - k:, n - k:] = "cloud"
    return lc


def make_scene(date: str, veg_loss: bool = False, cloud_frac: float = 0.0, seed: int = 0,
               drop_bands: tuple[str, ...] = (), already_scaled: bool = False, veg_gain: bool = False,
               lake_rise: bool = False) -> Raster:
    rng = np.random.default_rng(seed)
    bands, trs = {}, {}
    for res, names, n in ((10, BANDS_10, 64), (20, BANDS_20 + ["SCL"], 32)):
        lc = _landcover(n, veg_loss, cloud_frac, veg_gain, lake_rise)
        tr = Affine(res, 0, ORIGIN[0], 0, -res, ORIGIN[1])
        for b in names:
            if b in drop_bands:
                continue
            if b == "SCL":
                arr = np.vectorize(SCL_CLASS.get)(lc).astype(np.float32)
            else:
                refl = np.vectorize(lambda c: REFL[c][b])(lc).astype(np.float32)
                refl = refl * (1 + rng.normal(0, 0.02, refl.shape)).astype(np.float32)
                arr = refl if already_scaled else np.round(refl * 10000 + 1000).astype(np.float32)
            bands[b], trs[b] = arr, tr
    meta = {"type": "S2_L2A_stack", "sensor": "Sentinel-2", "level": "L2A", "boa_offset": "native", "date": date,
            "crs": CRS_UTM52, "scaled": False, "cloud_masked": False, "index_name": None}
    r = Raster(bands=bands, meta=meta, transforms=trs)
    from .tools import _derive_meta
    r.meta = _derive_meta(r)
    return r


def shift_grid(r: Raster, dx_m: float = 20.0) -> Raster:
    """Acquisition on a grid offset by dx_m metres (same CRS, same shape).

    Geography stays consistent (content moves with the transform), but pixel [i, j] of the two
    scenes no longer covers the same ground -> a tool that ignores transforms compares
    different places. This is a classic silent co-registration error.
    """
    s = copy.deepcopy(r)
    for b, arr in r.bands.items():
        t = r.transforms[b]
        k = int(round(dx_m / abs(t.a)))
        shifted = np.full_like(arr, np.nan)
        shifted[:, : arr.shape[1] - k] = arr[:, k:]
        s.bands[b] = shifted
        s.transforms[b] = Affine(t.a, t.b, t.c + dx_m, t.d, t.e, t.f)
    from .tools import _derive_meta
    s.meta = _derive_meta(s)
    return s


def static_meta(r: Raster) -> dict:
    """Metadata known before execution (catalog metadata): no transform/shape/stats."""
    m = copy.deepcopy(r.meta)
    for k in ("transform", "shape"):
        m.pop(k, None)
    return m
