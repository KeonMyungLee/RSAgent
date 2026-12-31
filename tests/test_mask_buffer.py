"""The shore buffer of the cloud mask is in metres, whatever the units of the raster's CRS."""
import numpy as np
import pytest

from rspkg import tools as T
from rspkg.synth import make_scene

CLASSES = [0, 1, 3, 6, 8, 9, 10]


def _square(flag, n):
    """The former implementation: any water pixel in a (2n+1) x (2n+1) window."""
    return np.lib.stride_tricks.sliding_window_view(np.pad(flag, n), (2 * n + 1, 2 * n + 1)).any(axis=(2, 3))


@pytest.mark.parametrize("n", [1, 2, 5, 40])
def test_growing_by_axis_equals_the_square_window(n):
    flag = np.random.default_rng(n).random((32, 27)) > 0.985
    assert np.array_equal(T._grow(flag, n, n), _square(flag, n))


def test_buffer_on_a_scene_delivered_in_degrees():
    """Metres divided by degrees gave a buffer of about 100,000 pixels and used up the memory."""
    r = T.reproject(make_scene("2026-08-01", seed=1), "EPSG:4326", "nearest")
    h, w = T._pixel_metres(r, "SCL")
    assert 15 < h < 25 and 15 < w < 25                             # a 20 m pixel
    masked = [np.isnan(T.mask_clouds_scl(r, CLASSES, water_buffer=b).bands["B4"]).mean() for b in (0, 20, 60)]
    assert masked[0] < masked[1] < masked[2] < 0.6
    utm = [np.isnan(T.mask_clouds_scl(make_scene("2026-08-01", seed=1), CLASSES, water_buffer=b).bands["B4"]).mean() for b in (20, 60)]
    border = np.isnan(T.mask_clouds_scl(r, [], water_buffer=0).bands["B4"]).mean()      # empty corners of the rotated grid
    assert masked[1] - border == pytest.approx(utm[0], abs=0.06) and masked[2] - border == pytest.approx(utm[1], abs=0.08)
