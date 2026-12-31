"""Remote sensing tool wrappers.

Every tool takes Raster objects and returns a Raster (or a Report) whose `meta` carries
exactly the attributes the RS-PKG conditions talk about: type, bands, resolution_m, crs,
transform, shape, date, scaled, cloud_masked, index_name. `describe()` adds output
statistics (min, max, mean, nodata_ratio, unique) for the runtime verifier.

Data model: one float32 array per band, NaN = NoData. 20 m bands keep their own grid until
resample_to_10m is applied, so resolution mixing is observable rather than hidden.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field

import numpy as np
from affine import Affine
from rasterio.crs import CRS
from rasterio.warp import Resampling, calculate_default_transform, reproject as rio_reproject

SCL_MASK_DEFAULT = (0, 1, 3, 8, 9, 10)  # nodata, saturated, cloud shadow, cloud med/high, cirrus
MAX_UNIQUE = 16


@dataclass
class Raster:
    bands: dict[str, np.ndarray]
    meta: dict
    transforms: dict[str, Affine] = field(default_factory=dict)  # per-band geotransform

    def band_transform(self, b: str) -> Affine:
        return self.transforms[b]

    def primary_band(self) -> str:
        return next(iter(self.bands))


@dataclass
class Report:
    values: dict
    meta: dict


# ------------------------------------------------------------------ helpers
def _derive_meta(r: Raster, **overrides) -> dict:
    meta = copy.deepcopy(r.meta)
    meta.update(overrides)
    meta["bands"] = list(r.bands)
    meta["resolution_m"] = {b: float(abs(r.transforms[b].a)) for b in r.bands}
    pb = r.primary_band() if r.bands else None
    meta["transform"] = list(r.transforms[pb])[:6] if pb else None
    meta["shape"] = list(r.bands[pb].shape) if pb else None
    return meta


def _new(bands: dict, transforms: dict, base_meta: dict, **overrides) -> Raster:
    r = Raster(bands=bands, meta=copy.deepcopy(base_meta), transforms=transforms)
    r.meta = _derive_meta(r, **overrides)
    return r


def describe(obj) -> dict:
    """Runtime statistics used by the runtime verifier."""
    if isinstance(obj, Report):
        return {k: v for k, v in obj.values.items() if isinstance(v, (int, float))}
    arrays = [a.ravel() for a in obj.bands.values() if a.size]
    if not arrays:
        return {}
    allv = np.concatenate(arrays)
    valid = allv[~np.isnan(allv)]
    stats = {"nodata_ratio": float(1.0 - valid.size / allv.size)}
    if valid.size:
        stats.update(min=float(valid.min()), max=float(valid.max()), mean=float(valid.mean()),
                     neg_ratio=float((valid < 0).mean()))
        uniq = np.unique(valid)
        stats["unique"] = [float(u) for u in uniq] if uniq.size <= MAX_UNIQUE else None
    else:
        stats.update(min=None, max=None, mean=None, unique=None)
    return stats


def _upsample_to(arr: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    fy, fx = shape[0] // arr.shape[0], shape[1] // arr.shape[1]
    if fy == fx == 1:
        return arr
    return np.repeat(np.repeat(arr, fy, axis=0), fx, axis=1)[: shape[0], : shape[1]]


def _normalized_difference(r: Raster, a: str, b: str, name: str) -> Raster:
    x, y = r.bands[a], r.bands[b]
    if x.shape != y.shape:
        # the raw tool does NOT refuse: it silently crops to the common extent (a silent error)
        h, w = min(x.shape[0], y.shape[0]), min(x.shape[1], y.shape[1])
        x, y = x[:h, :w], y[:h, :w]
    with np.errstate(divide="ignore", invalid="ignore"):
        nd = (x - y) / (x + y)
    nd[~np.isfinite(nd)] = np.nan
    return _new({name: nd.astype(np.float32)}, {name: r.transforms[a]}, r.meta,
                type="IndexRaster", index_name=name)


# -------------------------------------------------------------------- tools
def _nearest_index(src_tr, src_shape, shape, tr):
    """Row and column of the source pixel under each target pixel centre, and whether it lies inside the source."""
    x = tr.c + (np.arange(shape[1]) + 0.5) * tr.a
    y = tr.f + (np.arange(shape[0]) + 0.5) * tr.e
    col = np.floor((x - src_tr.c) / src_tr.a).astype(int)
    row = np.floor((y - src_tr.f) / src_tr.e).astype(int)
    inside = ((row >= 0) & (row < src_shape[0]))[:, None] & ((col >= 0) & (col < src_shape[1]))[None, :]
    return np.clip(row, 0, src_shape[0] - 1), np.clip(col, 0, src_shape[1] - 1), inside


def _scl_on_grid(bad: np.ndarray, scl_tr, shape, tr) -> np.ndarray:
    """Nearest-neighbour lookup of a 20 m SCL flag on another band's grid by geotransform (any ratio or offset);
    pixels outside the SCL extent count as flagged."""
    if scl_tr is None or tr is None:
        return _upsample_to(bad, shape)
    row, col, inside = _nearest_index(scl_tr, bad.shape, shape, tr)
    return bad[row][:, col] | ~inside


def _pixel_metres(r: Raster, band: str) -> tuple[float, float]:
    """Pixel height and width in metres. Degrees are converted at the raster's middle latitude (1 degree = 111.32 km)."""
    tr, rows = r.transforms[band], r.bands[band].shape[0]
    crs = CRS.from_string(r.meta["crs"]) if r.meta.get("crs") else None
    if crs is not None and crs.is_geographic:
        lat = np.radians(tr.f + tr.e * rows / 2)
        return abs(tr.e) * 111320, abs(tr.a) * 111320 * max(float(np.cos(lat)), 1e-6)
    return abs(tr.e), abs(tr.a)


def _grow(flag: np.ndarray, up_down: int, left_right: int) -> np.ndarray:
    """Dilate by a rectangle, one axis at a time (a square window costs its area per pixel)."""
    for axis, n in ((0, up_down), (1, left_right)):
        n = min(n, flag.shape[axis])                    # wider than the image changes nothing
        pad = [(n, n) if k == axis else (0, 0) for k in (0, 1)]
        flag = np.lib.stride_tricks.sliding_window_view(np.pad(flag, pad), 2 * n + 1, axis=axis).any(axis=-1)
    return flag


def mask_clouds_scl(r: Raster, classes=SCL_MASK_DEFAULT, water_buffer: float = 0) -> Raster:
    """Set pixels to NoData where the SCL class is in `classes`; if water (6) is masked, grow it by
    `water_buffer` metres so mixed shoreline pixels are excluded too (at least one SCL pixel if > 0)."""
    scl = r.bands["SCL"]
    bad = np.isin(scl, list(classes))
    if water_buffer and 6 in classes:
        bad |= _grow(scl == 6, *(max(1, round(water_buffer / m)) for m in _pixel_metres(r, "SCL")))
    out = {}
    for b, arr in r.bands.items():
        if b == "SCL":
            continue
        m = _scl_on_grid(bad, r.transforms.get("SCL"), arr.shape, r.transforms.get(b)) if r.transforms.get("SCL") is not None \
            else (_upsample_to(bad, arr.shape) if arr.shape != bad.shape else bad)
        a = arr.copy()
        a[m] = np.nan
        out[b] = a
    tr = {b: r.transforms[b] for b in out}
    return _new(out, tr, r.meta, cloud_masked=True)


def scale_reflectance(r: Raster, boa_add_offset: float = -1000, quantification: float = 10000) -> Raster:
    """reflectance = (DN + BOA_ADD_OFFSET) / QUANTIFICATION_VALUE (L2A, processing baseline >= 04.00)."""
    out = {b: ((a + boa_add_offset) / quantification).astype(np.float32) for b, a in r.bands.items() if b != "SCL"}
    if "SCL" in r.bands:
        out["SCL"] = r.bands["SCL"]
    return _new(out, dict(r.transforms), r.meta, scaled=True)


def restore_boa_offset(r: Raster, boa_add_offset: float = -1000) -> Raster:
    """Undo a distributor-applied BOA offset: DN_native = DN + |BOA_ADD_OFFSET| (SCL unchanged)."""
    out = {b: (a - boa_add_offset).astype(np.float32) if b != "SCL" else a for b, a in r.bands.items()}
    return _new(out, dict(r.transforms), r.meta, boa_offset="native")


def resample_to_10m(r: Raster) -> Raster:
    """Nearest-neighbour resampling of every band onto the finest (10 m) grid, by geotransform: after a reprojection
    the 10 m and 20 m grids are no longer an exact 2:1 pair. Pixels outside a band's extent become NaN."""
    ref = min(r.bands, key=lambda b: abs(r.transforms[b].a))
    shape, tr = r.bands[ref].shape, r.transforms[ref]
    out = {}
    for b, a in r.bands.items():
        if r.transforms[b] == tr and a.shape == shape:
            out[b] = a
            continue
        row, col, inside = _nearest_index(r.transforms[b], a.shape, shape, tr)
        out[b] = a[row][:, col] if inside.all() else np.where(inside, a[row][:, col], np.nan).astype(np.float32)
    return _new(out, {b: tr for b in out}, r.meta)


def reproject(r: Raster, target_crs: str, resampling: str = "bilinear") -> Raster:
    """Reproject every band to `target_crs` (bilinear for reflectance, nearest for SCL). `resampling` is not in the KG:
    the executor sets it to check how much an area depends on the method."""
    src_crs = CRS.from_string(r.meta["crs"])
    dst_crs = CRS.from_string(target_crs)
    out, trs = {}, {}
    for b, a in r.bands.items():
        h, w = a.shape
        left, top = r.transforms[b].c, r.transforms[b].f
        right = left + r.transforms[b].a * w
        bottom = top + r.transforms[b].e * h
        dst_tr, dw, dh = calculate_default_transform(src_crs, dst_crs, w, h, left, bottom, right, top)
        dst = np.full((dh, dw), np.nan, dtype=np.float32)
        rio_reproject(a.astype(np.float32), dst, src_transform=r.transforms[b], src_crs=src_crs,
                      dst_transform=dst_tr, dst_crs=dst_crs, src_nodata=np.nan, dst_nodata=np.nan,
                      resampling=Resampling.nearest if b == "SCL" else Resampling[resampling])
        out[b], trs[b] = dst, dst_tr
    res = _new(out, trs, r.meta, crs=target_crs)
    return res


def temporal_median_composite(*rasters: Raster) -> Raster:
    """Per-pixel NaN-median across acquisitions (bands and grids must match)."""
    first = rasters[0]
    out = {}
    for b in first.bands:
        stack = np.stack([rr.bands[b] for rr in rasters])
        with np.errstate(all="ignore"):
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                out[b] = np.nanmedian(stack, axis=0).astype(np.float32)
    date = "/".join(sorted(str(rr.meta.get("date")) for rr in rasters))
    return _new(out, dict(first.transforms), first.meta, date=date)


def compute_ndvi(r: Raster) -> Raster:
    return _normalized_difference(r, "B8", "B4", "NDVI")


def compute_ndwi(r: Raster) -> Raster:
    return _normalized_difference(r, "B3", "B8", "NDWI")


def compute_nbr(r: Raster) -> Raster:
    return _normalized_difference(r, "B8", "B12", "NBR")


def compute_ndbi(r: Raster) -> Raster:
    return _normalized_difference(r, "B11", "B8", "NDBI")


def align_to_reference(reference: Raster, target: Raster, resampling: str = "bilinear") -> Raster:
    """Resample `target` onto `reference`'s grid (bilinear). Output keeps target's metadata except the CRS, which is the
    reference's like the grid."""
    rb, tb = reference.primary_band(), target.primary_band()
    dst = np.full(reference.bands[rb].shape, np.nan, dtype=np.float32)
    rio_reproject(target.bands[tb].astype(np.float32), dst,
                  src_transform=target.transforms[tb], src_crs=CRS.from_string(target.meta["crs"]),
                  dst_transform=reference.transforms[rb], dst_crs=CRS.from_string(reference.meta["crs"]),
                  src_nodata=np.nan, dst_nodata=np.nan, resampling=Resampling[resampling])
    return _new({tb: dst}, {tb: reference.transforms[rb]}, target.meta, crs=reference.meta["crs"])


def raster_difference(earlier: Raster, later: Raster) -> Raster:
    """later - earlier. Silently crops to the common array extent if shapes differ."""
    a, b = earlier.bands[earlier.primary_band()], later.bands[later.primary_band()]
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
    d = (b[:h, :w] - a[:h, :w]).astype(np.float32)
    date = "/".join(sorted(str(x.meta.get("date")) for x in (earlier, later)))
    return _new({"DELTA": d}, {"DELTA": earlier.transforms[earlier.primary_band()]}, earlier.meta,
                type="IndexDelta", date=date)


def threshold_change(delta: Raster, t: float) -> Raster:
    d = delta.bands["DELTA"]
    m = np.where(np.isnan(d), np.nan, (np.abs(d) > t).astype(np.float32))
    return _new({"MASK": m.astype(np.float32)}, {"MASK": delta.transforms["DELTA"]}, delta.meta, type="ChangeMask",
                change_direction="both")


def threshold_loss(delta: Raster, t: float) -> Raster:
    """One-sided change: index decrease larger than t (delta = later - earlier < -t); increases are not marked."""
    d = delta.bands["DELTA"]
    m = np.where(np.isnan(d), np.nan, (d < -t).astype(np.float32))
    return _new({"MASK": m.astype(np.float32)}, {"MASK": delta.transforms["DELTA"]}, delta.meta, type="ChangeMask",
                change_direction="loss")


def threshold_water(idx: Raster, t: float) -> Raster:
    x = idx.bands[idx.primary_band()]
    m = np.where(np.isnan(x), np.nan, (x > t).astype(np.float32))
    return _new({"MASK": m.astype(np.float32)}, {"MASK": idx.transforms[idx.primary_band()]}, idx.meta,
                type="BinaryMask")


def zonal_change_area(mask: Raster) -> Report:
    """Area of pixels equal to 1, from the pixel size in CRS units (m2 only for projected CRSs)."""
    m = mask.bands["MASK"]
    tr = mask.transforms["MASK"]
    n = int(np.nansum(m == 1))
    area = n * abs(tr.a * tr.e)
    meta = copy.deepcopy(mask.meta)
    meta.update(type="AreaReport", bands=[], resolution_m={})
    for k in ("transform", "shape"):
        meta.pop(k, None)
    return Report(values={"changed_pixels": n, "changed_area_m2": float(area)}, meta=meta)


TOOLS = {
    "mask_clouds_scl": mask_clouds_scl,
    "scale_reflectance": scale_reflectance,
    "restore_boa_offset": restore_boa_offset,
    "resample_to_10m": resample_to_10m,
    "reproject": reproject,
    "temporal_median_composite": temporal_median_composite,
    "compute_ndvi": compute_ndvi,
    "compute_ndwi": compute_ndwi,
    "compute_nbr": compute_nbr,
    "compute_ndbi": compute_ndbi,
    "align_to_reference": align_to_reference,
    "raster_difference": raster_difference,
    "threshold_change": threshold_change,
    "threshold_loss": threshold_loss,
    "threshold_water": threshold_water,
    "zonal_change_area": zonal_change_area,
}

__all__ = ["Raster", "Report", "describe", "TOOLS", *TOOLS]


def compute_nd(r: Raster, index: str, a: str, b: str) -> Raster:
    """Generic normalized difference (a - b) / (a + b); band semantics are the caller's responsibility."""
    return _normalized_difference(r, a, b, index)


TOOLS["compute_nd"] = compute_nd
