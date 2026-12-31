"""RS-Fault-Real: the RS-Fault fault types injected into real Sentinel-2 L2A scenes.

Real scenes have no pixel ground truth, so each task carries a *reference*: the output of the clean expert
plan on the data that a correct workflow should use (for a cloudy or duplicated acquisition, the clear
alternative). A run is correct when its output matches the reference (area within 5 %, maps IoU >= 0.8).

Scenes come from the Earth Search STAC API (sentinel-2-l2a, Element 84) as windows of the public COGs and are
cached as .npz files.
"""
from __future__ import annotations

import copy
import io
import json
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from affine import Affine

from . import plans as P
from .orchestrator import CONFIGS, Orchestrator
from .rsfault import _reproject_both, classify
from .synth import shift_grid, static_meta
from .tools import Raster, Report, _derive_meta, reproject, scale_reflectance

STAC = "https://earth-search.aws.element84.com/v1/search"
ASSETS = {"B2": "blue", "B3": "green", "B4": "red", "B8": "nir", "B5": "rededge1", "B6": "rededge2",
          "B7": "rededge3", "B8A": "nir08", "B11": "swir16", "B12": "swir22", "SCL": "scl"}


def stac_item(item_id: str) -> dict:
    body = json.dumps({"collections": ["sentinel-2-l2a"], "ids": [item_id]}).encode()
    req = urllib.request.Request(STAC, data=body, headers={"content-type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=60).read())["features"][0]


class _RangeFile(io.RawIOBase):
    """Read-only HTTP file with Range requests (Python's TLS stack, so the workspace proxy's CA applies)."""

    def __init__(self, url):
        self.url, self.pos = url, 0
        head = urllib.request.Request(url, method="HEAD")
        self.size = int(urllib.request.urlopen(head, timeout=60).headers["Content-Length"])

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def read(self, n=-1):
        if n < 0:
            n = self.size - self.pos
        if n == 0 or self.pos >= self.size:
            return b""
        end = min(self.size, self.pos + n) - 1
        req = urllib.request.Request(self.url, headers={"Range": f"bytes={self.pos}-{end}"})
        for k in range(4):
            try:
                b = urllib.request.urlopen(req, timeout=120).read()
                break
            except Exception:
                if k == 3:
                    raise
        self.pos += len(b)
        return b

    def readinto(self, buf):
        b = self.read(len(buf))
        buf[:len(b)] = b
        return len(b)


class HTTPFS:
    """Minimal filesystem object for rasterio's `opener=`: keys -> URLs."""

    def __init__(self):
        self.urls, self.sizes = {}, {}

    def register(self, key, url):
        self.urls[key] = url
        return key

    def _u(self, path):
        k = str(path).lstrip("/")
        if k not in self.urls:
            raise FileNotFoundError(k)
        return self.urls[k]

    def open(self, path, mode="rb", **kw):
        return io.BufferedReader(_RangeFile(self._u(path)), buffer_size=1 << 16)

    def size(self, path):
        k = str(path).lstrip("/")
        if k not in self.sizes:
            self.sizes[k] = _RangeFile(self._u(path)).size
        return self.sizes[k]

    def isfile(self, path): return str(path).lstrip("/") in self.urls
    def isdir(self, path): return False
    def ls(self, path): return []
    def mtime(self, path): return 0


FS = HTTPFS()


def load_scene(item_id: str, x0: float, y1: float, size_m: float, cache: Path, native_dn: bool = True) -> Raster:
    """Window [x0, x0+size] x [y1-size, y1] (UTM metres, multiples of 20) of one L2A item, as DN floats
    (0 = NoData becomes NaN), 10 m and 20 m bands on their native grids.

    Earth Search COGs of baseline >= 04.00 carry `earthsearch:boa_offset_applied: true`: the -1000 BOA offset
    is already in the DNs. With native_dn=True the offset is undone (DN + 1000), restoring ESA's L2A product
    convention that the KG's scaling operator assumes; native_dn=False keeps the COG values as delivered.
    """
    import rasterio
    from rasterio.windows import from_bounds
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"{item_id}_{int(x0)}_{int(y1)}_{int(size_m)}.npz"
    if f.exists():
        z = np.load(f, allow_pickle=True)
        bands = {b: z[b] for b in ASSETS if b in z.files}
        trs = {b: Affine(*z[f"tr_{b}"]) for b in bands}
        crs, date, applied = str(z["crs"]), str(z["date"]), bool(z["boa_applied"])
    else:
        it = stac_item(item_id)
        crs = f"EPSG:{it['properties']['proj:epsg']}"
        date = it["properties"]["datetime"][:10]
        applied = bool(it["properties"].get("earthsearch:boa_offset_applied", False))
        bands, trs = {}, {}
        for b, key in ASSETS.items():
            k = FS.register(f"s2/{item_id}/{b}.tif", it["assets"][key]["href"])
            with rasterio.open(k, opener=FS) as src:
                w = from_bounds(x0, y1 - size_m, x0 + size_m, y1, src.transform).round_offsets().round_lengths()
                bands[b], trs[b] = src.read(1, window=w).astype(np.float32), src.window_transform(w)
        np.savez_compressed(f, crs=crs, date=date, boa_applied=applied, **bands,
                            **{f"tr_{b}": np.array(tuple(t)[:6]) for b, t in trs.items()})
    for b in list(bands):
        if b != "SCL":
            a = np.where(bands[b] == 0, np.nan, bands[b]).astype(np.float32)
            bands[b] = a + 1000.0 if (native_dn and applied) else a
    meta = {"type": "S2_L2A_stack", "sensor": "Sentinel-2", "level": "L2A", "boa_offset": "native", "date": date, "crs": crs,
            "scaled": False, "cloud_masked": False, "index_name": None, "item": item_id}
    if applied and not native_dn:
        meta["boa_offset"] = "applied"      # as the STAC item declares (earthsearch:boa_offset_applied)
    r = Raster(bands=bands, meta=meta, transforms=trs)
    r.meta = _derive_meta(r)
    return r


def shift_dn(r: Raster, delta: float) -> Raster:
    """DN + delta on every band but SCL (metadata unchanged)."""
    s = copy.deepcopy(r)
    for b in s.bands:
        if b != "SCL":
            s.bands[b] = s.bands[b] + delta
    return s


def prescaled(r: Raster) -> Raster:
    """The scene already converted to reflectance by an upstream tool, but declared as DN."""
    s = scale_reflectance(r)
    s.meta = dict(s.meta, scaled=False)
    return s


@dataclass
class RealTask:
    id: str
    fault: str
    kind: str
    goal: str
    plan: dict
    sources: dict
    rasters: dict
    catalog_meta: dict = field(default_factory=dict)
    ref_plan: dict = None          # clean expert plan
    ref_rasters: dict = None       # data that a correct workflow should use


def _meta(r):
    return static_meta(r)


def build_tasks(aoi: str, scenes: dict, water: bool = True, extra: dict | None = None) -> list[RealTask]:
    """scenes: t1, t2 (clear), t1b, t2b (clear alternatives), t2m (partly cloudy), t2c (very cloudy) -> Raster.
    extra: optional real-only variants, name -> (t1, t2[, reference rasters dict]), run with the clean vegetation plan."""
    t1, t2, t1b, t2b, t2m, t2c = (scenes[k] for k in ("t1", "t2", "t1b", "t2b", "t2m", "t2c"))
    tasks: list[RealTask] = []

    def mk(fid, kind, plan, a=t1, b=t2, cat=None, ref=None, ref_plan=None):
        srcs = {"t1": _meta(a), "t2": _meta(b)}
        rasters = {"t1": a, "t2": b}
        cm = {}
        for name, (r, slot) in (cat or {}).items():
            rasters[name] = r
            cm[name] = dict(_meta(r), slot=slot)
        tasks.append(RealTask(f"{aoi}:{fid}", fid, kind, plan["goal"], plan, srcs, rasters, cm,
                              ref_plan=ref_plan or plan, ref_rasters=ref or {"t1": t1, "t2": t2}))

    va, burn, wmap, wnd = P.veg_change_area(), P.burn_scar(), P.water_map(), P.water_nd()
    mk("C0 clean veg-area", "clean", va)
    mk("C1 clean burn", "clean", burn)
    if water:
        mk("C2 clean water", "clean", wmap)
        mk("C3 clean water (band-bound)", "clean", wnd)
    mk("F01 crs mismatch", "static", va, b=reproject(t2, "EPSG:32651"))
    mk("F02 missing NIR band", "static", va, a=_drop(t1, "B8"), cat={"t1b": (t1b, "t1")}, ref={"t1": t1b, "t2": t2})
    mk("F03 mixed resolution", "static", P.burn_scar(resample=False), ref_plan=burn)
    mk("F04 no mask, cloudy", "static", P.drop_step(va, "s4", "src:t2"), b=t2m, ref={"t1": t1, "t2": t2m}, ref_plan=va)
    mk("F06 double scaling", "static", P.edit(va, lambda p: (
        p["steps"].insert(2, P.s("x", "scale_reflectance", ["s2"])), p["steps"][3]["inputs"].__setitem__(0, "x"))),
       ref_plan=va)
    mk("F07 area in degrees", "static", _reproject_both(va, "EPSG:4326"), ref_plan=va)
    if water:
        mk("F08 NDVI for water", "static", P.water_map("compute_ndvi"), ref_plan=wmap)
    mk("F09 threshold out of range", "static", P.veg_change_area(t=3.0), ref_plan=va)
    mk("F10 wrong index for goal", "static",
       P.edit(P.veg_change_area(), lambda p: (p.update(goal="BurnScarMap"), p["steps"].pop())), ref_plan=burn)
    mk("F11 same date twice", "static", va, b=_dup(t1), cat={"t2b": (t2b, "t2")}, ref={"t1": t1, "t2": t2b})
    mk("F12 index mismatch", "static", P.edit(va, lambda p: p["steps"][5].update(operator="compute_ndwi")), ref_plan=va)
    if water:
        mk("F13 band swap (EB-observed)", "static", P.water_nd(a="B8", b="B3"), ref_plan=wnd)
        mk("F14 wrong band (EB-observed)", "static", P.water_nd(a="B3", b="B4"), ref_plan=wnd)
    mk("R1 already-scaled input", "runtime", va, a=prescaled(t1))
    mk("R2 cloudy acquisition", "runtime", va, b=t2c, cat={"t2b": (t2b, "t2")}, ref={"t1": t1, "t2": t2b})
    mk("R3 grid offset 20 m", "runtime", va, b=shift_grid(t2, 20.0))
    for name, v in (extra or {}).items():
        a, b, ref = (v + (None,))[:3]
        mk(name, "real", va, a=a, b=b, ref=ref)
    # the same vegetation-area tasks asked as loss, scored against the loss-only expert plan
    tasks += [replace(t, id=f"{aoi}:L-{t.fault}", fault=f"L-{t.fault}", goal="VegetationLossArea",
                      plan=P.to_loss(t.plan), ref_plan=P.to_loss(t.ref_plan))
              for t in tasks if t.goal == "VegetationChangeArea"]
    return tasks


def _dup(r: Raster) -> Raster:
    return copy.deepcopy(r)


def _drop(r: Raster, band: str) -> Raster:
    out = copy.deepcopy(r)
    out.bands.pop(band, None)
    out.transforms.pop(band, None)
    out.meta = _derive_meta(out)
    return out


def compare(output, ref) -> tuple[bool, float | None]:
    if output is None or ref is None:
        return False, None
    if isinstance(ref, Report):
        if not isinstance(output, Report):
            return False, None
        a, b = output.values.get("changed_area_m2", 0.0), ref.values.get("changed_area_m2", 0.0)
        err = (a - b) / b if b else None
        return err is not None and abs(err) <= 0.05, err
    m, mr = output.bands.get("MASK") if hasattr(output, "bands") else None, ref.bands.get("MASK")
    if m is None or mr is None or m.shape != mr.shape:
        return False, None
    p, t = m == 1, mr == 1
    iou = (p & t).sum() / max(1, (p | t).sum())
    return iou >= 0.8, float(iou)


def run(tasks, kg, policy_dir, configs=("no_verify", "static_only", "runtime_only", "detect_both", "full")):
    orch = Orchestrator(kg, policy_dir)
    rows, refs = [], {}
    for t in tasks:
        key = (json.dumps(t.ref_plan, sort_keys=True), tuple(sorted((k, v.meta.get("item"), id(v)) for k, v in t.ref_rasters.items())))
        if key not in refs:
            srcs = {k: _meta(v) for k, v in t.ref_rasters.items()}
            refs[key] = orch.run(copy.deepcopy(t.ref_plan), srcs, t.ref_rasters, {}, CONFIGS["no_verify"]).output
        ref = refs[key]
        for c in configs:
            tr = orch.run(copy.deepcopy(t.plan), copy.deepcopy(t.sources), t.rasters, copy.deepcopy(t.catalog_meta), CONFIGS[c])
            ok, score = compare(tr.output, ref)
            seen = {v["condition"] for v in tr.static_violations + tr.runtime_violations + tr.warnings}
            rows.append({"task": t.id, "fault": t.fault, "kind": t.kind, "config": c, "status": tr.status,
                         "outcome": classify(tr, ok), "score": score, "false_alarm": (t.kind == "clean" and tr.detected),
                         "edits": len(tr.edits), "conditions": sorted(seen), "exception": tr.exception,
                         "ref_area_m2": ref.values.get("changed_area_m2") if isinstance(ref, Report) else None})
    return rows
