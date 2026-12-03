#!/usr/bin/env python3
"""Local web page for the lunar simulation.

Serves one page plus a small JSON API.  Everything the page does goes through
:func:`moonlib.render_moon` and :func:`moonlib.render_region`, so the browser is
only a front end for the same code the command line runs.

Run it with::

    ./.venv/bin/python web/server.py --port 8765

and open the URL it prints.

Design notes
------------
The terrain pyramid is opened once, at startup, and reused for every request:
baking it on the first click would make that click take a minute.  Views are
cached against ``(instant, latitude, longitude)`` because the page asks for the
disk geometry on every keystroke.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import itertools
import csv
import hashlib
import json
import math
import os
import re
import select
import shutil
import zipfile
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache, partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

import moonlib  # noqa: E402
from moonlib.annotations import CLASS_LABELS, FEATURE_CLASSES, feature_class  # noqa: E402
from moonlib.annotations import (  # noqa: E402
    GroundFrameProjection, disk_frame, plan_annotations, region_frame,
)
from moonlib.clair_obscur import (  # noqa: E402
    CLAIR_OBSCUR_FILE, COLUMNS as CLAIR_COLUMNS, ORIGINAL_COLUMN,
    clair_rows, display_label, load_clair_obscur, read_clair_rows, spec_key,
)
from moonlib.crescent import crescent_geometry  # noqa: E402
from moonlib.events import (  # noqa: E402
    DAYLIGHT_INVISIBLE_PLANETS, MoonEvent, clair_obscur_events, event_metrics,
)
from moonlib.frames import moon_fixed_unit_vector, vector_to_spherical  # noqa: E402
from moonlib.labelpaint import find_label_font, paint_annotation_plan  # noqa: E402
from moonlib.models import MoonRenderSettings  # noqa: E402
from moonlib.moonview import (  # noqa: E402
    MAX_TILE_RESOLUTION, _band_workers, _region_camera, _selection_ground_frame,
    _straight_disk_radiance,
)
from moonlib.observing import landform_windows, point_observing_windows  # noqa: E402
from moonlib.photoproject import (  # noqa: E402
    clip_photo_tile, model_texture, photo_footprint, validate_project,
)

STATIC = Path(__file__).resolve().parent / "static"

#: Where the page's settings files live.  A directory of small ``.conf`` files
#: the user can copy around, commit, or hand to someone else; the page lists it
#: and loads one by name.
DEFAULT_SETTINGS_DIR = Path(__file__).resolve().parent / "settings"
#: The project-wide defaults the page applies before its first render.  It is
#: deliberately at the repository root, not in the per-user settings directory:
#: ``web/settings`` is the shelf of named files, this is the page's baseline.
DEFAULT_CONF = ROOT / "default.conf"
SETTINGS_SUFFIX = ".conf"
#: A settings file is one page of JSON; anything larger is not one.
SETTINGS_MAX_BYTES = 262_144
SETTINGS_NAME_MAX = 60

#: Preview renders are for aiming, not for looking at: small, one sample per
#: pixel, and few shadow steps.
PREVIEW_WIDTH = 560

#: Processing that changes nothing, for the "what the geometry produced" pane.
IDENTITY_PROCESSING = {
    "blur_strength": 0.0,
    "sharpen_strength": 0.0,
    "saturation": 1.0,
    "contrast": 1.0,
    "brightness": 0.0,
    "gain": 1.0,
    "offset": 0.0,
    "gamma": 1.0,
}
PREVIEW_SAMPLES = 1
PREVIEW_SHADOW_STEPS = 48
#: A whole-disk frame is at most 10000 px across, i.e. 370 m/px: 64 steps is
#: already finer than the terrain it samples.  Close-ups are the ones that need
#: depth, and 1.3.4 settled on 256 there (a grazing shadow edge is quantised by
#: the step length, and below that the tips read as a staircase).
DISK_SHADOW_STEPS = 64
#: Shadow steps for a close-up still.  64 was the historical default, but at a
#: grazing Sun its geometric march takes ~12 km strides at the far end and
#: quantises the shadow boundary into visible rectangular blocks.  256 cuts that
#: to about 3 km and keeps the 1.3.3 tip shape; 512 is cleaner still but costs
#: roughly twice as much again.  Animations stay at 48: every frame pays it.
REGION_SHADOW_STEPS = 256

#: Hard pixel caps.  A preview is re-rendered on every change of time or place,
#: The page's preview menu tops out here.  It is re-rendered on every change of
#: time or place, so the largest useful interactive size is 3000 px; above that
#: the wait stops feeling like a preview.  An output render is the user's call
#: -- the pane renders exactly what it is asked for -- so its cap is only a
#: memory guard against a typo, not a bound on useful work.  It matches the
#: whole-disk export's ceiling: a fine regional product (0.0592 km/px) over a
#: 500 km box needs ~8 700 px, and the old 8192 cut that request off just short.
MAX_PREVIEW_PX = 3000
DISK_SCALE_KM = 3697.0
DISK_HI_SCALES = {3000: 1.0, 4000: 0.5, 5000: 0.5, 6000: 0.5,
                  8000: 0.25, 10000: 0.25}
DISK_PYRAMID_DETAIL = 1
MAX_OUTPUT_PX = 10000
#: Default decimation of the colour mosaic cache: 2 keeps the old 19 px/deg
#: (~1.6 km/px) bake, which is small.  A finer cache (0 is the source's full
#: 76 px/deg, ~0.4 km/px and ~5.4 GB) can be baked explicitly; the server then
#: detects and uses the finest cache already on disk without changing this
#: default for a fresh installation.
ALBEDO_DETAIL = 2
#: The full disk has its own, much higher ceiling: it is the one picture worth
#: rendering at the terrain data's own limit, it is saved deliberately rather
#: than on every keystroke, and 10 000 px across is where the shipped LOLA
#: pyramid runs out of real detail (the disk is 0.94 of the frame).
MAX_DISK_PX = 10000
#: The smallest picture any endpoint will render: below this a "frame" is a
#: thumbnail with no room for a label, and the layout constants stop meaning
#: anything.
MIN_PX = 64

#: The finest scale worth rendering: the local LOLA DEM's own pixel size.  Below
#: it the ray march would interpolate the same terrain sample over and over --
#: more pixels, more minutes, no more detail.  This is the fallback for when no
#: raster is on disk; when one is, :func:`terrain_km_per_px` measures it.
TERRAIN_KM_PER_PX = 0.118

#: Ground kilometres per degree on the 1737.4 km sphere: what turns a raster's
#: width into pixels per degree, and back.
_KM_PER_DEGREE = math.radians(1.0) * 1737.4

#: Animations are a sequence of renders, so they run as a background job and the
#: page polls: a whole lunation at 1000 px is minutes, which no HTTP request can
#: wait for.  The finished MP4 is kept under the cache directory, and only the
#: How long a new render waits for a cancelled one to give the slot back.
#:
#: A frame stops at the end of the band it is tracing, and a band at 3000 px
#: with 2x2 sampling takes a few seconds; a reader who presses 终止 and then
#: 生成 should wait that out rather than be told to try again.
_RENDER_HANDOVER_SECONDS = 20.0


def _combined_cancel(
    frame_cancel: threading.Event,
    client_cancel: Optional[Callable[[], bool]],
) -> Callable[[], bool]:
    """One cancel predicate for the renderer: 终止 *or* a gone client.

    A browser tab closed mid-render used to leave the frame marching to the end
    of the image while a reloaded page was told "上一张还在渲染".  Publishing
    the disconnect on the frame's own event is what lets the next request wait
    for the handover instead of being refused by a frame nobody will ever see.
    """
    if client_cancel is None:
        return frame_cancel.is_set

    def cancelled() -> bool:
        if frame_cancel.is_set():
            return True
        if client_cancel():
            frame_cancel.set()
            return True
        return False

    return cancelled


def _transparent_disk(options: Any) -> bool:
    return isinstance(options, dict) and options.get("format") == "png" and options.get("background") is False


def _check_disk_cancelled(cancel: Optional[Callable[[], bool]]) -> None:
    if cancel is not None and cancel():
        raise moonlib.MoonlibError("全月面渲染已终止。")


#: last few are kept -- an animation is a file, not a session, so a handful is a
#: courtesy and a hundred is a leak.
ANIMATION_KEEP = 3
#: Ceiling on the frames one request may ask for.  A typo in the step (1 instead
#: of 3600) is the difference between a minute and a fortnight of ray marching,
#: and the guard is cheaper than cancelling it.
ANIMATION_MAX_FRAMES = 4000


def terrain_km_per_px() -> float:
    """Pixel size of the finest global DEM on disk, in kilometres.

    Measured from the raster's own width, not guessed from its file name.  The
    page clamps the finest scale it offers to this number, so a product whose
    name does not happen to carry a metric pixel size -- SLDEM2015 is
    distributed as so many pixels per degree -- would be sitting on disk while
    the page refused to ask for the detail it holds.
    """
    try:
        import moonlib
        sources = moonlib.terrain.global_dem_sources()
        if sources:
            return float(sources[0][1])
    except Exception:
        pass
    return TERRAIN_KM_PER_PX

#: Label defaults for /api/annotations.  The page sends its own when the user
#: picks a density, but a request that only says "annotate this frame" should
#: still come back with something sensible.
DEFAULT_LABELS = 30
DEFAULT_MIN_RADIUS_PX = 2.5
DEFAULT_LABEL_FONT_PX = 13.0
#: Official Chinese names unless the page asks otherwise.
DEFAULT_LANGUAGE = "zh"
#: Apparent radius at which a round feature also gets its rim drawn.
DEFAULT_OUTLINE_RADIUS_PX = 9.0

#: 测量工具's height profile: how many heights a line or a radius carries, and
#: how many azimuths are averaged into each ring of a circle.  The numbers and
#: their ceilings live in the library -- the map service asks the same questions
#: of the same DEM -- and are re-exported here as the page's defaults.
PROFILE_SAMPLES_DEFAULT = moonlib.terrain.PROFILE_SAMPLES
PROFILE_SAMPLES_MAX = moonlib.terrain.PROFILE_SAMPLES_MAX
PROFILE_AZIMUTHS_DEFAULT = moonlib.terrain.PROFILE_AZIMUTHS
PROFILE_AZIMUTHS_MAX = moonlib.terrain.PROFILE_AZIMUTHS_MAX
#: The radius the page measures distances on.  The Moon's surface radius varies
#: by a few kilometres, and a measurement stated against the reference sphere is
#: the one the reader can check against the angle the renderer reports.
PROFILE_RADIUS_KM = moonlib.terrain.MOON_REFERENCE_RADIUS_KM


# ---------------------------------------------------------------------------
# request parsing
# ---------------------------------------------------------------------------
def _f(payload: Dict[str, Any], key: str, default: float) -> float:
    """A float from one field of a request block, else *default*.

    This delegates to :func:`_finite` rather than doing its own ``float()``.
    The two used to be separate, and only ``_finite`` rejected a non-finite
    number, so the light options were guarded while the telescope, camera,
    selection and output blocks were not: a request carrying ``NaN`` for the
    aperture built a telescope whose plate scale was ``NaN``, and the frame
    came back with a NaN in its payload -- which is not JSON, so the page's
    ``JSON.parse`` rejected the whole response.  One coercer, one policy.
    """
    return _finite(payload.get(key), default)


def _opt_f(payload: Dict[str, Any], key: str) -> Optional[float]:
    value = _finite(payload.get(key), float("nan"))
    return None if value != value else value


def _obstacle_rects(value: Any) -> Tuple[Tuple[float, float, float, float], ...]:
    """Rectangles a label layout must keep clear of, in frame pixels.

    The page sends these for the parts of the picture that are already drawn by
    hand -- the movable scale bar, an inset -- so a landform name cannot be set
    on top of them.  Each entry is ``[x, y, width, height]``; a malformed entry
    is a bad request rather than a silently ignored rectangle, because the only
    caller is our own page and a silently dropped obstacle would show up as a
    label sitting on the scale bar with no way to see why.
    """
    if value in (None, (), []):
        return ()
    if not isinstance(value, (list, tuple)):
        raise moonlib.MoonlibError("obstacles must be a list of [x, y, width, height].")
    rects = []
    for entry in value:
        if not isinstance(entry, (list, tuple)) or len(entry) < 4:
            raise moonlib.MoonlibError(
                "each obstacle must have four numbers: [x, y, width, height]."
            )
        try:
            x, y, width, height = (float(entry[index]) for index in range(4))
        except (TypeError, ValueError):
            raise moonlib.MoonlibError(
                "obstacle coordinates must be numbers: [x, y, width, height]."
            ) from None
        if not all(math.isfinite(number) for number in (x, y, width, height)):
            raise moonlib.MoonlibError("obstacle coordinates must be finite numbers.")
        if width <= 0.0 or height <= 0.0:
            continue
        rects.append((x, y, width, height))
    return tuple(rects)


def parse_train(payload: Dict[str, Any]) -> moonlib.ImagingTrain:
    """Build the imaging train, falling back to the documented defaults.

    A blank field means "use the default", which is how the page can start with
    an 8-inch f/10 SCT and an IMX533C without the user typing anything.
    """
    scope = payload.get("telescope") or {}
    camera = payload.get("camera") or {}
    aperture = _f(scope, "aperture_mm", moonlib.DEFAULT_TELESCOPE.aperture_mm)
    focal_length = _opt_f(scope, "focal_length_mm")
    focal_ratio = None if focal_length else _f(
        scope, "focal_ratio", moonlib.DEFAULT_TELESCOPE.native_focal_ratio
    )
    telescope = moonlib.Telescope(
        aperture_mm=aperture,
        focal_ratio=focal_ratio,
        focal_length_mm=focal_length,
        barlow=_f(scope, "barlow", 1.0),
        back_focus=_f(scope, "back_focus", 1.0),
        obstruction=_f(scope, "obstruction", 0.34),
    )
    imx = moonlib.DEFAULT_CAMERA
    cam = moonlib.Camera(
        width_px=int(_f(camera, "width_px", imx.width_px)),
        height_px=int(_f(camera, "height_px", imx.height_px)),
        pixel_um=_f(camera, "pixel_um", imx.pixel_um),
        color=bool(camera.get("color", True)),
    )
    return moonlib.ImagingTrain(telescope, cam)


def _light_option(request: Dict[str, Any], block: str, key: str) -> Any:
    """One optical option, from the light block, a named block, or the top level.

    The page's controls describe the *light*, so ``lightPayload()`` sends them
    under one ``light`` key; a request may also carry its own copy inside a
    block (``preview`` for the disk preview, ``output`` for a close-up), and
    older clients put them at the top level.  The export path has no ``preview``
    block at all, so reading only that block used to silently render the saved
    file with the default photometric model instead of the one on screen.
    Returns a one-key mapping, ready for the parsers that follow, or ``{}``.
    """
    for bag in (request.get("light"), request.get(block), request):
        if isinstance(bag, dict) and bag.get(key) not in (None, ""):
            return {key: bag[key]}
    return {}


def _optical_model(bag: Any) -> str:
    """The photometric model a request asks for, or the project default.

    Bad values are not an error: a render that refuses to run because a stored
    .conf carries a model this build does not know is worse than one that runs
    with the default and says so.
    """
    value = str((bag or {}).get("photometric_model") or "").strip()
    converter = getattr(moonlib, "as_photometric_model", None)
    try:
        if converter is not None and value:
            return converter(value).value
    except Exception:
        pass
    return "lunar_lambert"


def _sun_samples(bag: Any) -> int:
    """How many points across the Sun's disc to sample; 1 is a point source.

    One sample is what the renderer has always used, and it is the fast end of
    the trade: a point Sun gives hard shadow edges, while a handful of samples
    across the disc gives the penumbra real shadows have.
    """
    try:
        return max(1, min(32, int((bag or {}).get("sun_samples") or 1)))
    except (TypeError, ValueError):
        return 1


def _parallel(value: Any) -> int:
    """How many CPU workers one render may use; ``0`` means "let the library".

    The page's 并行数 is a ceiling on *this* render rather than a process-wide
    setting: two requests must not fight over ``MOONLIB_BAND_WORKERS``.  A
    value above the machine's own count is clamped there, because spawning
    more threads than cores only adds context switches.
    """
    try:
        wanted = int(float(value))
    except (TypeError, ValueError):
        return 0
    if wanted <= 0:
        return 0
    return max(1, min(wanted, os.cpu_count() or 1))


def _finite(value: Any, default: float) -> float:
    """A float from a JSON field, or *default* for anything unusable.

    The page leaves optional fields blank, and a stored ``.conf`` may hold a
    string; neither should stop a render.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _component(bag: Any, key: str = "component") -> str:
    """Which radiance component a request wants.

    ``image`` is the normal display picture; ``sunlit`` and ``earthshine`` are
    the two physical halves exposed on their own, which is how a real
    earthshine photograph is assembled.
    """
    value = str((bag or {}).get(key) or "image").strip().lower()
    return value if value in ("image", "sunlit", "earthshine") else "image"


def _sky_ambient(bag: Any) -> float:
    """Skylight on shadowed ground, as a fraction of the incident sunlight.

    Optional and clamped, so a blank field or a stored ``.conf`` cannot make a
    render absurd: the term is a per-point horizon integral, and a value of a
    hundred would be brighter than the sunlight it is supposed to be a fraction
    of.
    """
    return max(0.0, min(20.0, _finite((bag or {}).get("sky_ambient"), 0.0)))


def _roughness(bag: Any) -> float:
    """Mean surface slope for micro-relief shadowing, degrees.

    Clamped to the range the reduction is documented for: past about 45 deg the
    surface is a boulder field and the one-parameter form is no longer saying
    anything useful, and a negative value would *brighten* shadowed ground.
    """
    return max(0.0, min(45.0, _finite((bag or {}).get("roughness_deg"), 0.0)))


def _terrain_denoise(bag: Any) -> int:
    """0 off, 1 light, 2 strong, 3 solar shading normals only."""
    try:
        value = int((bag or {}).get("terrain_denoise") or 0)
    except (TypeError, ValueError):
        return 0
    return 3 if value == 3 else max(0, min(2, value))


def _eclipse_photo_options(request: Dict[str, Any], block: str) -> Dict[str, Any]:
    on = _light_option(request, block, "eclipse_photo_hdr").get("eclipse_photo_hdr")
    value = _light_option(request, block, "eclipse_photo_strength").get("eclipse_photo_strength")
    strength = max(0.0, min(1.0, _finite(value, 1.0)))
    return {
        "eclipse_photo_hdr": on is True or str(on).strip().lower() in {"1", "true", "on"},
        "eclipse_photo_strength": strength,
    }


def _surface_texture(bag: Any) -> bool:
    """Whether the colour albedo mosaic is drawn.

    Missing or empty means yes, which is what every older request and stored
    .conf expects.  The page sends ``false`` for 黑白地貌.
    """
    value = (bag or {}).get("surface_texture")
    if value is None or value == "":
        return True
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {
        "0", "false", "off", "no", "none", "relief", "mono", "monochrome",
    }


def _tint(value: Any) -> Optional[Tuple[float, float, float]]:
    """The earthshine's spectral weighting, from whatever the request holds.

    Accepted as ``"0.87,0.96,1.17"`` or as a three-element list, because the
    page's control is a text field and a stored ``.conf`` holds a string.  The
    values are *relative*: the renderer normalises them by their mean, so only
    their ratios matter and any positive triple is usable.  Anything else --
    wrong count, non-numeric, non-positive -- means "use the default".
    """
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple)):
        # A .conf or a JSON client may hand over the triple directly.
        parts = [str(part) for part in value]
    else:
        parts = [part for part in re.split(r"[,;\s]+", str(value).strip()) if part]
    if len(parts) != 3:
        return None
    try:
        triple = tuple(float(part) for part in parts)
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(part) or part <= 0.0 for part in triple):
        return None
    return triple  # type: ignore[return-value]


def _earthshine(bag: Any) -> Dict[str, Any]:
    """Earthshine settings for one render.

    The physics is already done: the ephemeris supplies the Earth's phase,
    distance and hence the earthshine-to-sunlight irradiance ratio, so this
    only carries the artist's knobs and the choice of Earth albedo.  A blank
    albedo means "whatever the ephemeris default is" (0.367), and a blank gain
    means 1.0 -- the physically correct value.  Gain above 1 is a deliberate
    HDR composite, exactly like the CLI's ``--earthshine-gain``.
    """
    block = bag if isinstance(bag, dict) else {}
    albedo = _finite(block.get("earth_geometric_albedo"), 0.0)
    if not 0.0 < albedo <= 1.0:
        albedo = moonlib.moonview.DEFAULT_EARTH_GEOMETRIC_ALBEDO
    settings: Dict[str, Any] = {
        "earthshine": bool(block.get("on", True)),
        "earthshine_gain": max(0.0, min(100.0, _finite(block.get("gain"), 1.0))),
        "earth_geometric_albedo": albedo,
        "earth_samples": int(
            max(1, min(64, _finite(block.get("earth_samples"), 13)))
        ),
    }
    tint = _tint(block.get("tint"))
    if tint is not None:
        settings["earthshine_tint"] = tint
    return settings


#: Earth albedo / phase-function presets for the earthshine *curve*.  These are
#: display choices, not changes to the rendered disk: the render still uses the
#: Earth albedo from the simulation settings.
CURVE_EARTH_MODELS = {
    "simulation": {
        "label": "自定义（当前模拟设置）",
        "albedo": None,
        "phase": "lambert",
        "g": -0.33,
    },
    "allen": {
        "label": "Allen 1976 · 0.367 · Lambert",
        "albedo": 0.367,
        "phase": "lambert",
        "g": -0.33,
    },
    "vband": {
        "label": "V 波段 · 0.434 · Lambert",
        "albedo": 0.434,
        "phase": "lambert",
        "g": -0.33,
    },
    "robinson": {
        "label": "Robinson 2026 · 0.242 · Lambert",
        "albedo": 0.242,
        "phase": "lambert",
        "g": -0.33,
    },
    "robinson_hg": {
        "label": "Robinson 2026 · 0.23 · HG 相位",
        "albedo": 0.23,
        "phase": "hg",
        "g": -0.33,
    },
}


def _curve_earth_model(request: Dict[str, Any],
                       default_albedo: float) -> Dict[str, Any]:
    """Resolve the curve's Earth-albedo/phase preset.

    ``custom`` follows the simulation's Earth albedo; the named presets use the
    published value frozen into the menu.  Unknown keys fall back to ``custom``
    so a stale settings file cannot break the curve.
    """
    key = str(request.get("earthshine_model") or "simulation").strip().lower()
    preset = CURVE_EARTH_MODELS.get(key, CURVE_EARTH_MODELS["simulation"])
    if preset["albedo"] is None:
        albedo = float(default_albedo)
    else:
        albedo = float(preset["albedo"])
    if not 0.0 < albedo <= 1.0:
        albedo = moonlib.moonview.DEFAULT_EARTH_GEOMETRIC_ALBEDO
    return {
        "key": key if key in CURVE_EARTH_MODELS else "simulation",
        "label": preset["label"],
        "albedo": albedo,
        "phase": preset["phase"],
        "g": float(preset["g"]),
    }


#: The earthshine numbers a render reports back: the ephemeris values the frame
#: was actually drawn with, not the ones the request asked for.
_EARTHSHINE_STAT_KEYS = (
    "earthshine_on",
    "earthshine_ratio",
    "earthshine_magnitude",
    "earthshine_apparent_magnitude",
    "earth_illuminated_percent",
    "earth_phase_angle_deg",
    "earth_angular_diameter_deg",
    "earth_distance_km",
    "earth_geometric_albedo",
    "earthshine_gain",
    "earthshine_tint",
)


def _earthshine_stats(stats: Dict[str, Any]) -> Dict[str, Any]:
    """Pick the earthshine report out of a render's stats."""
    return {key: stats[key] for key in _EARTHSHINE_STAT_KEYS if key in stats}


def _apply_region_mask(image: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Zero everything outside a corrected selection.

    The arrays are float radiance (one channel or RGB); the mask is a 2-D
    coverage map.  Keeping this in one place means the cached linear frame and
    the finished picture can never disagree about where the selection was.
    """
    array = np.asarray(image, dtype=np.float32)
    coverage = np.asarray(mask, dtype=np.float32)
    if array.ndim == 2:
        return array * coverage
    return array * coverage[..., None]


def _ellipse_region_mask(width: int, height: int) -> np.ndarray:
    """A filled ellipse inscribed in the close-up frame.

    The ellipse selection is the sky footprint; the close-up camera covers its
    bounding rectangle, so the ellipse touches the middle of each edge.  The
    preview is masked to that exact shape, which is what makes the on-screen
    frame agree with the elliptical selector and the round model.
    """
    from PIL import Image, ImageDraw

    width = max(8, int(width))
    height = max(8, int(height))
    image = Image.new("L", (width, height), 0)
    ImageDraw.Draw(image).ellipse((0, 0, width - 1, height - 1), fill=255)
    return np.asarray(image, dtype=np.float32) / 255.0


def _selection_ground_bounds(selection: Dict[str, Any]):
    bounds = selection.get("ground_box")
    if bounds is None:
        return None
    try:
        bounds = tuple(float(value) for value in bounds)
    except (TypeError, ValueError) as error:
        raise moonlib.MoonlibError("选框的投影范围须为四个有限数值。") from error
    if len(bounds) != 4 or not all(np.isfinite(bounds)):
        raise moonlib.MoonlibError("选框的投影范围须为四个有限数值。")
    return bounds


def _corrected_ground_frame(patch: Any, width: int, height: int, ellipse: bool):
    if ellipse:
        w, h = patch.ground_half_width_km, patch.ground_half_height_km
        bounds = (-w, w, -h, h)
    else:
        bounds = patch.ground_box
    x0, x1, y0, y1 = bounds
    return {
        "bounds_km": list(bounds),
        "km_per_pixel": max((x1 - x0) / width, (y1 - y0) / height),
        "radius_km": float(patch.reference_radius_km),
        "up": patch.up0.tolist(),
        "u": patch.u.tolist(),
        "v": patch.v.tolist(),
        "ellipse": ellipse,
    }


def _orthorectify_region(
    sunlit: np.ndarray, earthshine: Optional[np.ndarray], frame: Any,
    ground: Dict[str, Any], width: int, height: int,
):
    """Sample both radiance components onto the same rectangular or elliptical patch."""
    x0, x1, y0, y1 = ground["bounds_km"]
    step = ground["km_per_pixel"]
    radius = ground["radius_km"]
    gx = ((np.arange(width) + 0.5 - width / 2) * step + (x0 + x1) / 2)[None, :]
    up, u, v = (np.asarray(ground[key]) for key in ("up", "u", "v"))
    components = [sunlit] if earthshine is None else [sunlit, earthshine]
    outputs = [np.zeros((height, width) + image.shape[2:], dtype=np.float32)
               for image in components]
    covered = 0
    for first in range(0, height, 128):
        last = min(first + 128, height)
        gy = ((height / 2 - np.arange(first, last) - 0.5) * step + (y0 + y1) / 2)[:, None]
        z2 = radius * radius - gx * gx - gy * gy
        gx_local, gy_local = (2 * gx - x0 - x1) / (x1 - x0), (2 * gy - y0 - y1) / (y1 - y0)
        if ground["ellipse"]:
            inside = gx_local * gx_local + gy_local * gy_local <= 1.0
        else:
            inside = (np.abs(gx_local) <= 1) & (np.abs(gy_local) <= 1)
        inside &= z2 >= 0
        normal = (np.sqrt(np.maximum(z2, 0.0))[..., None] * up
                  + gx[..., None] * u + gy[..., None] * v) / radius
        projected = frame.project_directions(normal.reshape(-1, 3))
        band_shape = (last - first, width)
        sx, sy = (projected[key].reshape(band_shape) for key in ("x", "y"))
        inside &= np.einsum("...i,i->...", normal, frame.origin) > radius
        inside &= (sx >= -0.5) & (sx <= frame.width - 0.5)             & (sy >= -0.5) & (sy <= frame.height - 0.5)
        covered += np.count_nonzero(inside)
        sx = np.clip(sx[inside], 0, frame.width - 1)
        sy = np.clip(sy[inside], 0, frame.height - 1)
        ix, iy = sx.astype(np.intp), sy.astype(np.intp)
        jx, jy = np.minimum(ix + 1, frame.width - 1), np.minimum(iy + 1, frame.height - 1)
        for image, output in zip(components, outputs):
            fx, fy = (sx - ix), (sy - iy)
            if image.ndim == 3:
                fx, fy = fx[:, None], fy[:, None]
            top = image[iy, ix] * (1 - fx) + image[iy, jx] * fx
            bottom = image[jy, ix] * (1 - fx) + image[jy, jx] * fx
            output[first:last][inside] = top * (1 - fy) + bottom * fy
    return outputs[0], outputs[1] if earthshine is not None else None, covered / (height * width)


# Match the single-component tone curves used by CLI exports.
_COMPONENT_TONES = {"sunlit": "srgb", "earthshine": "linear"}


def _component_exposure(values: np.ndarray) -> float:
    """The scalar that exposes one component to its own range.

    Sunlight and earthshine are about twelve magnitudes apart, so a component
    written at the scene's exposure -- the one the renderer meters for the
    sunlit surface -- is pure black.  This is the same rule
    :func:`_component_image` applies to the full disk, and the same one the CLI
    applies to its radiance exports: the 99.9th percentile of the positive
    samples, which is the percentile the renderer itself meters on, brought to
    white.  It is returned as a *scale* rather than as a finished picture
    because the close-up's component still has to go through the instrument the
    user set up: the auto-exposure is one number, and blur, noise, sharpening,
    orientation and the display controls are all defined at whatever exposure
    they are handed.
    """
    positive = np.asarray(values, dtype=np.float64)
    positive = positive[positive > 0.0]
    if positive.size == 0:
        return 1.0
    return 1.0 / max(float(np.percentile(positive, 99.9)), 1e-30)


def _component_image(render: Any, component: str) -> np.ndarray:
    """The display image, or one of the two physical components on its own.

    Sunlight and earthshine differ by about twelve magnitudes, so a component
    written at the scene's exposure would be pure black; each is exposed to its
    own range instead.  ``image`` ignores this and returns what the render
    already produced.
    """
    if component == "image":
        return render.image
    from moonlib.moonview import apply_tone_mapping

    field = getattr(render, component, None)
    if field is None:  # pragma: no cover - both are kept for every web render
        raise moonlib.MoonlibError(f"这一帧没有保留 {component} 分量。")
    values = np.asarray(field, dtype=np.float64)
    positive = values[values > 0.0]
    if positive.size == 0:
        return apply_tone_mapping(
            values, tone=_COMPONENT_TONES[component], auto_exposure=False
        )
    # The same 99.9th percentile the renderer meters on, so the two agree about
    # what "correctly exposed" means.
    peak = float(np.percentile(positive, 99.9))
    radiance = values / max(peak, 1e-30)
    alpha = getattr(render, "disk_alpha", None)
    if alpha is not None:
        _straight_disk_radiance(radiance, alpha)
    return apply_tone_mapping(
        radiance, tone=_COMPONENT_TONES[component],
        auto_exposure=False,
        eclipse_hdr_strength=_component_eclipse_strength(render, component),
    )


def _component_eclipse_strength(render: Any, component: str) -> float:
    stats = getattr(render, "stats", None) or {}
    return float(stats.get("eclipse_hdr_strength", 0.0)) if component == "sunlit" else 0.0


def _component_linear(render: Any, component: str) -> np.ndarray:
    """One component exposed to its own range: the field ``_component_image`` tones.

    A component save (地照 off, so the sunlit half alone) is metered on its own
    99.9th percentile, which is not the exposure the whole frame was metered at.
    The HDR pair has to be built from the same one the base picture uses, or its
    gain map would be anchored on a different white than the picture it sits in.
    """
    field = np.asarray(getattr(render, component), dtype=np.float64)
    return field * _component_exposure(field)


class _ExposedRender:
    """Just enough of a ``MoonRender`` for :func:`moonlib.sdr_hdr_pair`.

    The component carries its own exposure (``exposure_scale = 1``) and
    the photographic grade the pair will apply after measuring the white level.
    """

    def __init__(self, image: np.ndarray, linear: np.ndarray, strength: float) -> None:
        self.image = image
        self.sunlit = linear
        self.earthshine = None
        self.stats = {"exposure_scale": 1.0, "eclipse_hdr_strength": strength}


def _tz_offset(request: Dict[str, Any]) -> float:
    """Hours to add to UTC for the times shown on the page."""
    value = (request.get("when") or {}).get("tz_offset_hours")
    try:
        return float(value)
    except (TypeError, ValueError):
        return 8.0


def parse_observer(when: Dict[str, Any]) -> moonlib.Observer:
    site = when.get("observer") or {}
    # 裸眼3D places its two virtual stations several Earth radii out along a
    # chosen axis; the height is what turns a surface site into that station.
    return moonlib.Observer(
        lat=_f(site, "lat", 30),
        lon=_f(site, "lon", 120),
        height_km=_f(site, "height_km", 0.0),
        name=str(site.get("name") or "observer"),
    )


def parse_viewpoint(request: Dict[str, Any]) -> str:
    """The requested viewpoint, with a safe fallback to the normal Earth view.

    A hand-edited ``.conf`` or an old bookmark must not make a render fail: an
    unknown value means "near side", not a 400.  The page only sends the two
    known values, so this is a guard rather than a user-facing choice.
    """
    when = request.get("when") or {}
    value = when.get("viewpoint")
    if value is None:
        value = request.get("viewpoint")
    try:
        return moonlib.as_viewpoint(value).value
    except Exception:
        return "earth"


def _manual_light_view(view: Any, request: Dict[str, Any]):
    light = request.get("manual_sun")
    if light is None:
        return view
    if not isinstance(light, dict):
        raise moonlib.MoonlibError("手动光照参数无效。")
    lon, lat = _ground_pair(light, "光照参考点")
    altitude = _opt_f(light, "altitude_deg")
    azimuth = {"N": 0, "E": 90, "S": 180, "W": 270}.get(str(light.get("direction")))
    if altitude is None or not -90 <= altitude <= 90 or azimuth is None:
        raise moonlib.MoonlibError("手动光照需要东南西北方位及 −90–90° 的高度。")
    up = moon_fixed_unit_vector(lat, lon)
    arc = math.radians(lon)
    east = np.array([-math.sin(arc), math.cos(arc), 0.0])
    north = np.cross(up, east)
    az, alt = math.radians(azimuth), math.radians(altitude)
    direction = math.sin(alt) * up + math.cos(alt) * (math.cos(az) * north + math.sin(az) * east)
    solar = vector_to_spherical(direction)
    phase_cos = float(np.clip(np.dot(direction, view.observer_direction), -1, 1))
    return replace(view, sun_direction=tuple(direction), sub_solar_lon_deg=solar.lon_deg,
                   sub_solar_lat_deg=solar.lat_deg, colongitude_deg=(90.0 - solar.lon_deg) % 360.0,
                   phase_angle_deg=math.degrees(math.acos(phase_cos)),
                   illuminated_fraction=0.5 * (1.0 + phase_cos), artificial_light=True)


def _render_sun(view: Any) -> Dict[str, float]:
    return {"lon": view.sub_solar_lon_deg, "lat": view.sub_solar_lat_deg}


MODEL_PHOTO_MAX_BYTES = 64 * 1024 * 1024


def _model_photo(request: Dict[str, Any]):
    bag = request.get("photo_texture")
    if bag is None:
        return None
    if not isinstance(bag, dict):
        raise moonlib.MoonlibError("实拍纹理需要照片和 MoonLabeler 工程。")
    project = dict(validate_project(bag.get("project")))
    url = str(bag.get("image") or "")
    header, comma, encoded = url.partition(",")
    if not comma or not header.startswith("data:") or not header.endswith(";base64"):
        raise moonlib.MoonlibError("实拍纹理缺少照片。")
    if len(encoded) > 4 * ((MODEL_PHOTO_MAX_BYTES + 2) // 3):
        raise moonlib.MoonlibError("照片超过 64 MB。")
    from PIL import Image, ImageOps

    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MODEL_PHOTO_MAX_BYTES:
            raise ValueError("照片超过 64 MB")
        with Image.open(io.BytesIO(raw)) as source:
            if source.width * source.height > 80_000_000:
                raise ValueError("照片像素过多")
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise moonlib.MoonlibError(f"无法读取照片：{error}") from error
    declared = project.get("image_size")
    if declared is not None and tuple(declared) != image.size:
        raise moonlib.MoonlibError("照片尺寸与 MoonLabeler 工程的 image_size 不一致。")
    project["image_size"] = list(image.size)
    return project, np.asarray(image)


# ---------------------------------------------------------------------------
# the two things the page can ask for
# ---------------------------------------------------------------------------
def _finest_baked_albedo_detail(dem_source: Optional[Path]) -> Optional[int]:
    """The finest colour cache already baked for *dem_source*, if any.

    The default bake stays at ``albedo_detail=2`` so a fresh checkout does not
    silently spend gigabytes.  A reader who asks for the high-precision colour
    cache (``albedo_detail=0``) should get it on the next server start without
    having to edit code, so the server prefers what is already on disk.
    """
    if dem_source is None:
        return None
    wanted = str(Path(dem_source).expanduser().resolve())
    root = moonlib.terrain.terrain_cache_root()
    details = []
    for manifest in sorted(root.glob("*/manifest.json")):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            source = payload.get("source", {}).get("dem", {}).get("path")
            request = payload.get("request") or {}
            if source is None or "albedo_detail" not in request:
                continue
            if str(Path(source).expanduser().resolve()) != wanted:
                continue
            details.append(int(request["albedo_detail"]))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return min(details) if details else None


def _disk_albedo_detail(dem_source: Optional[Path]) -> int:
    # Keep enough LROC samples for the 128 ppd source to improve the native
    # full-disk frame. At detail 2 the colour mosaic would still cap it at 2300 px.
    default = 1 if dem_source and dem_source.stem.lower().startswith("ldem_128") else ALBEDO_DETAIL
    cached = _finest_baked_albedo_detail(dem_source)
    return min(default, cached) if cached is not None else default


def _baked_dem_sources() -> Dict[str, float]:
    """``{source path: dem detail}`` for every pyramid already on disk.

    A pyramid costs gigabytes and, from a 34 GB product, the better part of an
    hour.  Which ones exist is therefore part of "what this installation is
    built around": the app keeps drawing from the product it already has a cache
    for and only switches when the reader asks.
    """
    root = moonlib.terrain.terrain_cache_root()
    found: Dict[str, float] = {}
    for manifest in sorted(root.glob("*/manifest.json")):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            source = payload["source"]["dem"]["path"]
            detail = int(payload["request"]["dem_detail"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # A bake made through the CLI may record a relative path; the menu
        # discovers absolute ones.  Compare the resolved paths, not the strings.
        found[str(Path(source).expanduser().resolve())] = float(detail)
    return found


def _baked_pyramids() -> List[Dict[str, Any]]:
    """Every baked whole-disk pyramid, finest first.

    One entry per DEM that has a cache.  The resolution comes from the level-0
    shape in the manifest rather than from the file name: a ``ldem_64`` cache
    baked at dem_detail=1 is a 32 ppd pyramid, and the menu should say what the
    picture is actually made of.  Two caches of the same product (a rebuilt one
    plus an older detail) collapse to the finer entry; the older one is still on
    disk but is not a second choice a reader needs.
    """
    root = moonlib.terrain.terrain_cache_root()
    found: Dict[str, Dict[str, Any]] = {}
    for manifest in sorted(root.glob("*/manifest.json")):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            source = Path(payload["source"]["dem"]["path"]).expanduser().resolve()
            detail = int(payload["request"].get("dem_detail", 0))
            levels = (payload.get("dem") or {}).get("levels") or []
            shape = (levels[0].get("shape") if levels else None) \
                or (payload.get("dem") or {}).get("source_shape") or []
            width = int(shape[1]) if len(shape) > 1 else 0
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
        if width <= 0 or not source.is_file():
            continue
        pixels_per_degree = width / 360.0
        km_per_px = (2.0 * math.pi * 1737.4) / width
        entry = {
            "id": str(source),
            "name": source.name,
            "dem_detail": detail,
            "pixels_per_degree": round(pixels_per_degree, 2),
            "km_per_px": km_per_px,
            "metres_per_px": km_per_px * 1000.0,
            "cache": manifest.parent.name,
            "baked": True,
        }
        previous = found.get(str(source))
        if previous is None or km_per_px < previous["km_per_px"]:
            found[str(source)] = entry
    return sorted(found.values(), key=lambda item: item["km_per_px"])


def _pyramid_source_file() -> Path:
    """Where the chosen whole-disk pyramid is remembered between runs."""
    return moonlib.cache_dir() / "pyramid_source.json"


def _remembered_pyramid() -> Optional[Path]:
    """The pyramid the reader picked last time, if its product is still here."""
    try:
        chosen = Path(str(json.loads(
            _pyramid_source_file().read_text(encoding="utf-8"))["id"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return chosen if any(
        item["id"] == str(chosen) for item in _baked_pyramids()) else None


def _dem_source_file() -> Path:
    """Where the chosen product is remembered between runs."""
    return moonlib.cache_dir() / "dem_source.json"


def _discovered_dem_path(value: Path) -> Optional[Path]:
    """Accept a raster's real path and return the ID used by the data menu."""
    candidate = value.expanduser().resolve()
    return next((path for path, _ in moonlib.discover_dem_sources()
                 if path.resolve() == candidate), None)


def _remembered_source() -> Optional[Path]:
    """The product the reader picked last time, if it is still on disk."""
    try:
        chosen = Path(str(json.loads(
            _dem_source_file().read_text(encoding="utf-8"))["id"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return _discovered_dem_path(chosen)


def _pyramid_dem_source() -> Optional[Path]:
    """The product the full-disk pyramid is built from.

    The finest one that already has a pyramid, else the finest there is.  This
    is deliberately *not* the reader's 数据源 choice: switching source must not
    mean "the next start spends an hour baking 34 GB", and a close-up reads its
    pixels straight from the chosen product anyway.  Baking a different source
    stays an explicit act -- drop the file in and run the terrain bake.
    """
    sources = moonlib.discover_dem_sources()
    if not sources:
        return None
    baked = _baked_dem_sources()
    for path, _km in sources:
        if str(path.expanduser().resolve()) in baked:
            return path
    # Nothing is baked yet.  Prefer a conventional ``ldem_<ppd>`` product over
    # the SLDEM hybrid when both are at the same resolution: the full disk gains
    # nothing from SLDEM's stereo fill, and baking the 34 GB hybrid on first
    # render would be a surprise.  A machine that only has SLDEM still gets it.
    for path, _km in sources:
        if path.stem.lower().startswith("ldem_"):
            return path
    return sources[0][0]


_BLENDER_PREVIEW_TEMPLATE = r'''# -*- coding: utf-8 -*-
import bpy, math
from mathutils import Vector

GLB = __GLB__
OUT = __OUT__
SOLAR_ALT = __SOLAR_ALT__
SOLAR_AZ = __SOLAR_AZ__
HAS_SOLAR = __HAS_SOLAR__
DEFAULT_SCENE = __DEFAULT_SCENE__
NOTE = __NOTE__

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=GLB)
model = next((o for o in bpy.data.objects if o.type == 'MESH'), None)
if model is None:
    raise RuntimeError("GLB 中没有可用的网格")

corners = [model.matrix_world @ Vector(c) for c in model.bound_box]
min_x = min(v.x for v in corners); max_x = max(v.x for v in corners)
min_y = min(v.y for v in corners); max_y = max(v.y for v in corners)
min_z = min(v.z for v in corners); max_z = max(v.z for v in corners)
center = Vector(((min_x + max_x) / 2.0, (min_y + max_y) / 2.0, (min_z + max_z) / 2.0))
dims = Vector((max_x - min_x, max_y - min_y, max_z - min_z))
size = max(dims.x, dims.y, dims.z, 1e-6)
scale = size / 0.2


def set_render(scene):
    engines = [item.identifier for item in
               bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items]
    scene.render.engine = 'BLENDER_EEVEE_NEXT' if 'BLENDER_EEVEE_NEXT' in engines else 'BLENDER_EEVEE'
    scene.eevee.taa_render_samples = 64
    scene.render.resolution_x = 1600
    scene.render.resolution_y = 1200
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.film_transparent = False
    try:
        scene.view_settings.view_transform = 'AgX'
    except Exception:
        pass
    try:
        scene.view_settings.look = 'AgX - Medium High Contrast'
    except Exception:
        pass


def make_world(name, color, strength):
    world = bpy.data.worlds.new(name)
    world.use_nodes = True
    nodes = world.node_tree.nodes
    bg = nodes.get("Background")
    if bg is None:
        bg = nodes.new("ShaderNodeBackground")
        out = nodes.get("World Output") or nodes.new("ShaderNodeOutputWorld")
        world.node_tree.links.new(bg.outputs[0], out.inputs[0])
    bg.inputs["Color"].default_value = color
    bg.inputs["Strength"].default_value = strength
    return world


def sun_euler(alt_deg, az_deg):
    alt = math.radians(alt_deg)
    az = math.radians(az_deg)
    to_sun = Vector((
        math.sin(az) * math.cos(alt),
        math.cos(az) * math.cos(alt),
        math.sin(alt),
    ))
    return (-to_sun).to_track_quat('-Z', 'Y').to_euler()


def make_sun(name, alt_deg, az_deg, energy, scene):
    data = bpy.data.lights.new(name, type='SUN')
    data.energy = energy
    data.angle = math.radians(0.53)
    data.use_shadow = True
    try:
        data.use_temperature = True
        data.temperature = 5778.0
    except Exception:
        data.color = (1.0, 0.96, 0.90)
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    obj.rotation_euler = sun_euler(alt_deg, az_deg)
    return obj


studio = bpy.context.scene
studio.name = "Studio"
bpy.ops.mesh.primitive_plane_add(
    size=size * 8.0,
    location=(center.x, center.y, min_z - size * 0.002),
)
floor = bpy.context.object
floor.name = "Studio floor"
fm = bpy.data.materials.new("Studio floor")
fm.use_nodes = True
b = fm.node_tree.nodes.get("Principled BSDF")
b.inputs["Base Color"].default_value = (0.035, 0.040, 0.050, 1.0)
b.inputs["Roughness"].default_value = 0.92
floor.data.materials.append(fm)
studio.world = make_world("Studio world", (0.010, 0.015, 0.030, 1.0), 0.35)

target = bpy.data.objects.new("Camera target", None)
studio.collection.objects.link(target)
target.location = center

cam_data = bpy.data.cameras.new("Camera_ThreeQuarter")
cam = bpy.data.objects.new("Camera_ThreeQuarter", cam_data)
studio.collection.objects.link(cam)
cam.location = center + Vector((0.58, -0.72, 0.38)).normalized() * (size * 2.2)
cam_data.lens = 55.0
cam_data.sensor_width = 36.0
cam_data.clip_start = size * 0.002
cam_data.clip_end = size * 100.0
tr = cam.constraints.new(type='TRACK_TO')
tr.target = target
tr.track_axis = 'TRACK_NEGATIVE_Z'
tr.up_axis = 'UP_Y'
studio.camera = cam

top_data = bpy.data.cameras.new("Camera_Top")
top = bpy.data.objects.new("Camera_Top", top_data)
studio.collection.objects.link(top)
top.location = (center.x, center.y, max_z + size * 2.0)
top.rotation_euler = (0.0, 0.0, 0.0)
top_data.type = 'ORTHO'
top_data.ortho_scale = max(dims.x, dims.y) * 1.15
top_data.clip_start = size * 0.002
top_data.clip_end = size * 100.0

make_sun("Low side sun", 13.0, 250.0, 7.0, studio)
fill_data = bpy.data.lights.new("Cool fill", type='AREA')
fill_data.energy = 0.65 * scale * scale
fill_data.shape = 'DISK'
fill_data.size = 0.7 * scale
fill_data.color = (0.55, 0.70, 1.0)
fill = bpy.data.objects.new("Cool fill", fill_data)
studio.collection.objects.link(fill)
fill.location = center + Vector((-0.28, 0.22, 0.40)) * scale
fill.rotation_euler = (center - fill.location).to_track_quat('-Z', 'Y').to_euler()

rim_data = bpy.data.lights.new("Right rim", type='AREA')
rim_data.energy = 1.4 * scale * scale
rim_data.shape = 'DISK'
rim_data.size = 0.45 * scale
rim_data.color = (0.65, 0.80, 1.0)
rim = bpy.data.objects.new("Right rim", rim_data)
studio.collection.objects.link(rim)
rim.location = center + Vector((0.42, -0.06, 0.13)) * scale
rim.rotation_euler = (center - rim.location).to_track_quat('-Z', 'Y').to_euler()

set_render(studio)
studio.view_settings.exposure = 0.35
studio.render.filepath = "//blender_preview.png"


def link_scene(name):
    scene = bpy.data.scenes.new(name)
    for obj in (model, target, cam, top):
        if obj.name not in scene.collection.objects:
            scene.collection.objects.link(obj)
    scene.camera = cam
    set_render(scene)
    return scene


lunar = link_scene("Lunar Sun")
lunar.world = make_world("Lunar sky", (0.0, 0.0, 0.0, 1.0), 0.0)
if HAS_SOLAR:
    make_sun("Lunar Sun (infinite)", SOLAR_ALT, SOLAR_AZ, 6.0, lunar)
else:
    make_sun("Lunar Sun (infinite)", 25.0, 250.0, 6.0, lunar)
lunar.view_settings.exposure = 0.35
lunar.render.filepath = "//blender_lunar_sun.png"

term = link_scene("Lunar Terminator")
term.world = make_world("Lunar terminator sky", (0.0, 0.0, 0.0, 1.0), 0.0)
make_sun("Terminator Sun (infinite)", 10.0, 250.0, 9.0, term)
term.view_settings.exposure = 0.0
term.render.filepath = "//blender_lunar_terminator.png"

text = bpy.data.texts.new("场景说明")
text.write(NOTE)

target_scene = bpy.data.scenes.get(DEFAULT_SCENE) or studio
bpy.context.window.scene = target_scene
bpy.ops.wm.save_as_mainfile(filepath=OUT, compress=True)
print("SAVED", OUT, [s.name for s in bpy.data.scenes], "DEFAULT", target_scene.name)
'''


def _blender_preview_script(
    glb_path: Path,
    blend_path: Path,
    note: str,
    solar_alt: float,
    solar_az: float,
    has_solar: bool,
    default_scene: str = "Studio",
) -> str:
    """The Python script Blender runs to turn the exported GLB into a scene.

    Blender is optional at run time but is the only thing that can write a
    ``.blend``: the web server generates the same GLB the page exports, imports
    it here, adds the studio/lunar light rig and cameras, and saves a compressed
    file with the texture already packed.
    """
    return (
        _BLENDER_PREVIEW_TEMPLATE
        .replace("__GLB__", repr(str(glb_path)))
        .replace("__OUT__", repr(str(blend_path)))
        .replace("__SOLAR_ALT__", repr(float(solar_alt)))
        .replace("__SOLAR_AZ__", repr(float(solar_az)))
        .replace("__HAS_SOLAR__", repr(bool(has_solar)))
        .replace("__DEFAULT_SCENE__", repr(str(default_scene)))
        .replace("__NOTE__", repr(str(note)))
    )


def _find_blender() -> Optional[Path]:
    """Locate a Blender executable, without requiring it for the rest of the app."""
    override = os.environ.get("MOONLIB_BLENDER")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return path
    found = shutil.which("blender")
    if found:
        return Path(found)
    for path in sorted(
        Path("/Applications").glob("Blender*.app/Contents/MacOS/Blender"),
        reverse=True,
    ):
        if path.is_file():
            return path
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if not base:
            continue
        for path in sorted(
            Path(base).glob("Blender Foundation/Blender*/blender.exe"),
            reverse=True,
        ):
            if path.is_file():
                return path
    return None


def _run_blender(
    blender: Path,
    script_path: Path,
    blend_path: Path,
    timeout: float = 180.0,
) -> None:
    command = [
        str(blender),
        "-b",
        "--factory-startup",
        "--python-exit-code", "1",
        "--python", str(script_path),
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError as exc:
        raise moonlib.MoonlibError(
            f"Blender 可执行文件不存在：{blender}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise moonlib.MoonlibError(
            "Blender 生成预览场景超时。"
        ) from exc
    if result.returncode != 0 or not blend_path.is_file() or blend_path.stat().st_size == 0:
        lines = (result.stderr or result.stdout or "").strip().splitlines()[-6:]
        detail = " / ".join(lines) if lines else f"退出码 {result.returncode}"
        raise moonlib.MoonlibError(f"Blender 生成预览场景失败：{detail}")


_BLENDER_GLOBE_TEMPLATE = r'''# -*- coding: utf-8 -*-
import bpy, math
from mathutils import Vector, Matrix

GLB = __GLB__
OUT = __OUT__
SUB_OBSERVER_LON = __SUB_OBSERVER_LON__
SUB_OBSERVER_LAT = __SUB_OBSERVER_LAT__
SUBSOLAR_LON = __SUBSOLAR_LON__
SUBSOLAR_LAT = __SUBSOLAR_LAT__
NOTE = __NOTE__

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=GLB)
model = next((o for o in bpy.data.objects if o.type == 'MESH'), None)
if model is None:
    raise RuntimeError("GLB 中没有可用的网格")

corners = [model.matrix_world @ Vector(c) for c in model.bound_box]
min_x = min(v.x for v in corners); max_x = max(v.x for v in corners)
min_y = min(v.y for v in corners); max_y = max(v.y for v in corners)
min_z = min(v.z for v in corners); max_z = max(v.z for v in corners)
center = Vector(((min_x + max_x) / 2.0, (min_y + max_y) / 2.0, (min_z + max_z) / 2.0))
dims = Vector((max_x - min_x, max_y - min_y, max_z - min_z))
radius = max(dims.x, dims.y, dims.z) / 2.0
if radius <= 0.0:
    radius = 0.1


def set_render(scene):
    engines = [item.identifier for item in
               bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items]
    scene.render.engine = 'BLENDER_EEVEE_NEXT' if 'BLENDER_EEVEE_NEXT' in engines else 'BLENDER_EEVEE'
    scene.eevee.taa_render_samples = 64
    scene.render.resolution_x = 1600
    scene.render.resolution_y = 1600
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.film_transparent = False
    try:
        scene.view_settings.view_transform = 'AgX'
    except Exception:
        pass
    try:
        scene.view_settings.look = 'AgX - Medium High Contrast'
    except Exception:
        pass


def make_world(name, color, strength):
    world = bpy.data.worlds.new(name)
    world.use_nodes = True
    nodes = world.node_tree.nodes
    bg = nodes.get("Background")
    if bg is None:
        bg = nodes.new("ShaderNodeBackground")
        out = nodes.get("World Output") or nodes.new("ShaderNodeOutputWorld")
        world.node_tree.links.new(bg.outputs[0], out.inputs[0])
    bg.inputs["Color"].default_value = color
    bg.inputs["Strength"].default_value = strength
    return world


def direction(lon_deg, lat_deg):
    lon = math.radians(lon_deg)
    lat = math.radians(lat_deg)
    return Vector((
        math.cos(lat) * math.cos(lon),
        math.cos(lat) * math.sin(lon),
        math.sin(lat),
    ))


def make_sun(name, to_sun, energy, scene):
    data = bpy.data.lights.new(name, type='SUN')
    data.energy = energy
    data.angle = math.radians(0.53)
    data.use_shadow = True
    try:
        data.use_temperature = True
        data.temperature = 5778.0
    except Exception:
        data.color = (1.0, 0.96, 0.90)
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    obj.rotation_euler = (-to_sun).to_track_quat('-Z', 'Y').to_euler()
    return obj


# The phase camera sits at the current sub-observer point, with lunar north up.
obs = direction(SUB_OBSERVER_LON, SUB_OBSERVER_LAT)
lon = math.radians(SUB_OBSERVER_LON)
lat = math.radians(SUB_OBSERVER_LAT)
east = Vector((-math.sin(lon), math.cos(lon), 0.0))
north = Vector((-math.sin(lat) * math.cos(lon),
                -math.sin(lat) * math.sin(lon),
                math.cos(lat)))
if north.length < 1e-9:
    north = Vector((1.0, 0.0, 0.0))
right = north.cross(obs)
if right.length < 1e-9:
    right = east
right.normalize()
north = obs.cross(right)
north.normalize()
cam_data = bpy.data.cameras.new("Camera_Phase")
cam = bpy.data.objects.new("Camera_Phase", cam_data)
bpy.context.scene.collection.objects.link(cam)
cam.location = center + obs * (radius * 3.2)
rot = Matrix((right, north, obs)).transposed()
cam.matrix_world = Matrix.Translation(cam.location) @ rot.to_4x4()
cam_data.lens = 50.0
cam_data.sensor_width = 36.0
cam_data.clip_start = radius * 0.005
cam_data.clip_end = radius * 100.0

top_data = bpy.data.cameras.new("Camera_Top")
top = bpy.data.objects.new("Camera_Top", top_data)
bpy.context.scene.collection.objects.link(top)
top.location = center + Vector((0.0, 0.0, radius * 3.2))
top.rotation_euler = (0.0, 0.0, 0.0)
top_data.type = 'ORTHO'
top_data.ortho_scale = radius * 2.15
top_data.clip_start = radius * 0.005
top_data.clip_end = radius * 100.0

# Current phase: the Sun is exactly at the current subsolar point.
phase = bpy.context.scene
phase.name = "Current phase"
phase.camera = cam
phase.world = make_world("Deep space", (0.006, 0.008, 0.014, 1.0), 0.18)
make_sun("Phase Sun (infinite)", direction(SUBSOLAR_LON, SUBSOLAR_LAT), 6.0, phase)
set_render(phase)
phase.view_settings.exposure = 0.25
phase.render.filepath = "//moon_globe_phase.png"

text = bpy.data.texts.new("场景说明")
text.write(NOTE)

bpy.context.window.scene = phase
bpy.ops.wm.save_as_mainfile(filepath=OUT, compress=True)
print("SAVED", OUT, [s.name for s in bpy.data.scenes])
'''


def _blender_globe_script(
    glb_path: Path,
    blend_path: Path,
    note: str,
    sub_observer_lon: float,
    sub_observer_lat: float,
    subsolar_lon: float,
    subsolar_lat: float,
) -> str:
    return (
        _BLENDER_GLOBE_TEMPLATE
        .replace("__GLB__", repr(str(glb_path)))
        .replace("__OUT__", repr(str(blend_path)))
        .replace("__SUB_OBSERVER_LON__", repr(float(sub_observer_lon)))
        .replace("__SUB_OBSERVER_LAT__", repr(float(sub_observer_lat)))
        .replace("__SUBSOLAR_LON__", repr(float(subsolar_lon)))
        .replace("__SUBSOLAR_LAT__", repr(float(subsolar_lat)))
        .replace("__NOTE__", repr(str(note)))
    )


class MoonService:
    """Holds the terrain and the view cache, so requests stay cheap."""

    def __init__(self, settings_dir: Optional[Path] = None) -> None:
        self._lock = threading.Lock()
        # Held for the length of a ray march, so two of them cannot run at once.
        self._render_lock = threading.Lock()
        # Blender is a separate process and needs a whole scene directory; one
        # preview at a time keeps two imports from competing for memory.
        self._blender_lock = threading.Lock()
        # The whole-Moon mesh and equirectangular albedo are independent of the
        # selection; build them once per terrain object.
        self._globe_lock = threading.Lock()
        self._globe_cache: Optional[Tuple[int, bytes, Dict[str, Any]]] = None
        # Low-resolution equirectangular textures for the full-disk 3D view.
        self._texture_cache: Dict[Tuple[Any, ...], bytes] = {}
        # The flag the running render polls.  Set by /api/cancel, replaced at the
        # start of every render: a cancel that arrives after the frame it was
        # meant for must not stop the next one.
        self._cancel_event = threading.Event()
        self._terrain = None
        #: Which product the full-disk pyramid is drawn from, and (through the
        #: library preference) the one close-up windows are cut from.  Starts at
        #: the product this machine already has a pyramid for, so dropping a
        #: finer raster into ``kernels/`` does not silently re-bake the world.
        self._dem_source = _remembered_pyramid() or _pyramid_dem_source()
        # The 数据源 menu chooses what *windows and the reported floor* are made
        # of; the pyramid above is a separate, slower decision.
        moonlib.set_preferred_dem(_remembered_source() or self._dem_source)
        self._views: Dict[Tuple[str, float, float], Any] = {}
        self._terrain_seconds = 0.0
        self.settings = SettingsStore(settings_dir or DEFAULT_SETTINGS_DIR)
        # The editable Clair-Obscur table: built-in rows plus a local user
        # table.  It is read on first use and only re-read on 刷新, so editing
        # the file cannot change a forecast mid-session.
        self._clair_user_path = Path(
            os.environ.get("MOONLIB_CLAIR_USER_CSV")
            or (self.settings.directory / "clair_obscur_user.csv")
        )
        self._clair_builtin_path = moonlib.config.package_data_dir() / CLAIR_OBSCUR_FILE
        self._clair_lock = threading.RLock()
        self._clair_specs_cache = None
        # The last geometric render, kept as *linear radiance*.  Blur, sharpen,
        # tone and the level controls are all operations on this array, so they
        # must not force the ray march to run again: a slider drag would other-
        # wise cost a full render every time.  Keyed by a counter the client
        # echoes back, so a stale page cannot process the wrong frame.
        self._linear: Optional[np.ndarray] = None
        # The same frame with its two physical halves kept apart, at the same
        # exposure as ``_linear`` -- they add up to it exactly.  Keeping them is
        # what lets 分量出图 hand back the sunlit or the earthshine on its own,
        # and it costs one array the march has already produced: the renderer
        # traced the two separately and summed them.
        self._linear_sunlit: Optional[np.ndarray] = None
        self._linear_earthshine: Optional[np.ndarray] = None
        self._linear_id: Optional[str] = None
        self._linear_meta: Dict[str, Any] = {}
        self._linear_context: Dict[str, Any] = {}
        # The terrain the cached close-up was actually traced against.  It may
        # be a finer regional window than ``self.terrain()``; annotations have
        # to stand on the same ground as the pixels, not on a coarser pyramid.
        self._linear_terrain: Any = None
        # The view and camera the cached frame was rendered with.  Labels have
        # to describe *that* frame, not whatever the observer fields say now: a
        # page that changes the time and then labels the picture still on
        # screen would otherwise draw names for a geometry nobody can see.
        self._linear_view: Any = None
        self._catalogue: Optional[Tuple[Any, ...]] = None
        self._catalogue_stamp_cache: Optional[Tuple[Tuple[str, int, int], ...]] = None
        self._feature_index: Optional[Dict[str, Any]] = None
        # Background animations: the job table is small and guarded by its own
        # lock, because a thread writes into it while requests read from it.
        self._animations: Dict[str, Dict[str, Any]] = {}
        self._animation_seq = 0
        self._animation_lock = threading.Lock()
        #: The running job's cancel flag, if any.  A preview must not preempt a
        #: background animation: that would silently turn a film into a still.
        self._animation_cancel: Optional[threading.Event] = None
        #: Region downloads (数据源 → 下载此区域).  Small, guarded by its own
        #: lock, and keyed the same way the animations are.
        self._patches: Dict[str, Dict[str, Any]] = {}
        self._patch_cancels: Dict[str, threading.Event] = {}
        self._patch_seq = 0
        self._patch_lock = threading.Lock()
        #: 重新构建金字塔: one long bake at a time, with its own progress.
        self._rebuild: Dict[str, Any] = {
            "running": False, "fraction": 0.0, "message": "",
            "error": "", "source": None, "source_name": "",
            "started": None, "finished": None, "seconds": 0.0,
        }
        self._rebuild_lock = threading.Lock()
        self._counter = 0

    def terrain(self):
        with self._lock:
            if self._terrain is None:
                started = time.time()
                self._terrain = moonlib.open_terrain(
                    dem=self._dem_source, detail=DISK_PYRAMID_DETAIL,
                    albedo_detail=_disk_albedo_detail(self._dem_source),
                )
                self._terrain_seconds = time.time() - started
            return self._terrain

    def reload_terrain(self) -> None:
        """Forget the terrain and every frame derived from it.

        The service watches the external ``kernels/`` directory.  When a DEM or
        colour raster is added/replaced while the server is running, this drops
        the old pyramid picks and cached frames; the next request reopens the
        finest raster now on disk without restarting the process.
        """
        with self._render_lock:
            with self._lock:
                self._terrain = None
                self._terrain_seconds = 0.0
                self._dem_source = _pyramid_dem_source()
                moonlib.set_preferred_dem(
                    _remembered_source() or self._dem_source)
                self._views.clear()
                self._globe_cache = None
                self._texture_cache.clear()
                self._catalogue = None
                self._feature_index = None
                self._linear = None
                self._linear_sunlit = None
                self._linear_earthshine = None
                self._linear_id = None
                self._linear_meta.clear()
                self._linear_context.clear()
                self._linear_terrain = None
                self._linear_view = None

    # -- 数据源 -----------------------------------------------------------
    def disk_preview_modes(self, sources=None) -> Dict[str, Any]:
        sources = moonlib.discover_dem_sources() if sources is None else sources
        spacing = None
        terrain = self._terrain
        if terrain is not None:
            spacing = terrain.dem.km_per_pixel(0)
            if terrain.albedo is not None:
                # The native image resolves both relief and the colour mosaic.
                spacing = max(spacing, terrain.albedo.km_per_pixel(0))
        if spacing is None:
            spacing = next((km * (2 ** DISK_PYRAMID_DETAIL) for path, km in sources
                            if path == self._dem_source), None)
        return {
            "native_px": min(MAX_DISK_PX, max(MIN_PX, round(DISK_SCALE_KM / spacing))) if spacing else 2300,
            "hi": {str(width): scale for width, scale in DISK_HI_SCALES.items()
                   if any(km <= scale for _, km in sources)},
        }

    def _disk_hi_terrain(self, scale: float,
                         cancel: Optional[Callable[[], bool]] = None):
        sources = [(path, km) for path, km in moonlib.discover_dem_sources() if km <= scale]
        if not sources:
            raise moonlib.MoonlibError(f"本地没有支持 {scale:g} km/px 的全球 DEM。")
        source, spacing = max(sources, key=lambda item: item[1])
        detail = max(0, math.floor(math.log2(scale / spacing)))
        pyramid = self.terrain()
        if source == self._dem_source and detail == DISK_PYRAMID_DETAIL:
            return pyramid
        terrain = moonlib.terrain
        rasters = terrain.find_sources(dem=source)
        cache = terrain.terrain_cache_root() / "disk-hi"
        target = cache / terrain._cache_key(rasters, detail, 2, False)
        manifest = target / "manifest.json"
        if not manifest.is_file():
            cache.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".building-", dir=cache) as directory:
                staging = Path(directory)
                baked = terrain.bake_terrain_cache(
                    rasters, cache=staging, detail=detail, include_albedo=False,
                    progress=lambda _fraction, _message: _check_disk_cancelled(cancel),
                )
                _check_disk_cancelled(cancel)
                # Older interrupted builds can leave a directory with levels
                # and no manifest. Only replace it after a complete build.
                previous = staging / "incomplete"
                if target.exists() and not manifest.is_file():
                    try:
                        target.rename(previous)
                    except FileNotFoundError:
                        pass
                try:
                    baked.rename(target)
                except OSError:
                    if not manifest.is_file():
                        if previous.exists() and not target.exists():
                            previous.rename(target)
                        raise
        refined = moonlib.open_terrain(
            sources=rasters, detail=detail, include_albedo=False, cache=cache, bake=False,
        )
        refined.albedo = pyramid.albedo
        return refined

    def data_sources(self) -> Dict[str, Any]:
        """Every global DEM this install can draw, plus the ones it knows about.

        Discovery, not a hard-coded list: the menu shows what actually parsed as
        a global raster, so `ldem_512.tif` appearing after the download is the
        same event as it appearing here.  ``selected`` is the product in use --
        the one chosen last time, or the one this machine already has a pyramid
        for.  ``online`` names the products that are *not* on this machine and
        says how to get them; a page that offers a source it cannot draw is
        worse than one that says "run this".
        """
        found = moonlib.discover_dem_sources()
        chosen = moonlib.preferred_dem()
        sources = []
        for path, km in found:
            stat = path.stat()
            # A one-line provenance note where the file name alone does not say
            # what it is.  The SLDEM global mosaic is a hybrid: its mid-latitudes
            # are the stereo-filled product and its polar caps are LOLA.
            lowered = path.name.lower()
            if "sldem" in lowered:
                note = ("±60° 内为 SLDEM2015（辉夜号 TC 立体填缝），"
                        "极区复用 LOLA 512")
            elif "ldem_512" in lowered:
                note = "LOLA GDR V3.0，59.2 m 全球拼接"
            elif lowered == "ldem_128.tif":
                note = "LOLA GDR V3.0，237 m 全球数据"
            elif lowered == "ldem_128_usgs.tif":
                note = "USGS LOLA 重采样，237 m 全球数据"
            else:
                note = ""
            sources.append({
                "id": str(path),
                "name": path.name,
                "note": note,
                "km_per_px": float(km),
                "metres_per_px": km * 1000.0,
                "pixels_per_degree": int(round(_KM_PER_DEGREE / km)),
                "bytes": int(stat.st_size),
                "mtime": int(stat.st_mtime),
            })
        active = moonlib.global_dem_sources()
        # The online group is the *patch* catalogue, not a second copy of the
        # local one: these are the products a region download can fetch, and
        # none of them is on disk as a global raster (that is why they are
        # "online").  Claiming one is 已在本机 because a local source happens to
        # have the same pixel size would be a lie about which data is being
        # drawn.
        from moonlib import online as online_products

        online = [
            {**entry, "available": False}
            for entry in online_products.catalogue()
        ]
        pyramids = _baked_pyramids()
        active_pyramid = str(self._dem_source) if self._dem_source else None
        if active_pyramid and not any(
                item["id"] == active_pyramid for item in pyramids):
            # A product that is on disk but has no cache yet is the pyramid the
            # first full-disk render will bake.  Keep it in the menu, marked,
            # rather than showing an empty control on a fresh install.
            for path, km in found:
                if str(path) == active_pyramid:
                    pyramids.insert(0, {
                        "id": str(path), "name": path.name, "dem_detail": None,
                        "pixels_per_degree": round(_KM_PER_DEGREE / km, 2),
                        "km_per_px": float(km),
                        "metres_per_px": float(km) * 1000.0,
                        "cache": None, "baked": False,
                    })
                    break
        return {
            "sources": sources,
            "selected": str(chosen) if chosen is not None else None,
            # What the page may offer as the finest scale: the resolution of the
            # product in use, which is what a render would actually have.
            "floor_km_per_px": float(active[0][1]) if active else None,
            "online": online,
            "pyramids": pyramids,
            "pyramid_selected": active_pyramid,
            "disk_preview": self.disk_preview_modes(found),
        }

    def set_data_source(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Switch the DEM every later frame is drawn from.

        ``None``/``"auto"`` goes back to the finest raster on disk.  A path that
        is not one of the discovered global rasters is refused: accepting it
        would leave the page claiming a source it is not drawing.
        """
        wanted = request.get("id")
        if wanted in (None, "", "auto"):
            chosen = moonlib.set_preferred_dem(_pyramid_dem_source())
        else:
            candidate = Path(str(wanted))
            source = _discovered_dem_path(candidate)
            if source is None:
                raise moonlib.MoonlibError(
                    f"数据源不在可用列表里：{candidate.name}"
                )
            chosen = moonlib.set_preferred_dem(source)
        # The *pyramid* is deliberately left alone.  A full-disk frame at the
        # page's 10000 px ceiling is 370 m/px and only ever samples the 474 m
        # level, so rebuilding an 11 GB pyramid for a finer product would buy
        # nothing and cost an hour; what a finer product does buy is close-up
        # windows, which are cut straight from the source file and need no
        # pyramid at all.  Choosing a source therefore changes what close-ups
        # and the 物理分辨率 floor are made of, immediately.
        with self._lock:
            self._views.clear()
        self._remember_source(chosen)
        payload = self.data_sources()
        return {"selected": str(chosen) if chosen is not None else None,
                "sources": payload["sources"],
                "floor_km_per_px": payload["floor_km_per_px"],
                # What the full disk will keep drawing from: a statement about
                # the picture on screen, which the source choice does not move.
                "pyramid": Path(self._dem_source).name if self._dem_source else None}

    def set_pyramid(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Switch the whole-disk picture to another baked pyramid.

        The close-up source (数据源) is deliberately untouched: the two menus
        answer different questions.  This one decides what the full disk is made
        of; it only accepts a product that already has a cache, because choosing
        an unbaked one would silently start an hour-long bake.
        """
        wanted = request.get("id")
        candidate = Path(str(wanted)).expanduser().resolve() if wanted else None
        available = {item["id"] for item in _baked_pyramids()}
        if candidate is None or str(candidate) not in available:
            raise moonlib.MoonlibError(
                "金字塔不在已烘焙的列表里；先按当前数据源重建一次。"
            )
        self.reload_terrain()
        with self._lock:
            self._dem_source = candidate
            self._terrain = None
        self._remember_pyramid(candidate)
        self.terrain()
        payload = self.data_sources()
        return {
            "selected": str(candidate),
            "name": candidate.name,
            "pyramids": payload["pyramids"],
            "disk_preview": payload["disk_preview"],
        }

    def _remember_pyramid(self, chosen: Optional[Path]) -> None:
        """Persist the 金字塔 choice so the next start opens the same product."""
        try:
            _pyramid_source_file().parent.mkdir(parents=True, exist_ok=True)
            _pyramid_source_file().write_text(
                json.dumps({"id": str(chosen) if chosen is not None else None,
                            "name": chosen.name if chosen is not None else None},
                           ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:  # pragma: no cover - a read-only cache is not fatal
            pass

    def _remember_source(self, chosen: Optional[Path]) -> None:
        """Persist the 数据源 choice so the next start opens the same product."""
        try:
            _dem_source_file().parent.mkdir(parents=True, exist_ok=True)
            _dem_source_file().write_text(
                json.dumps({"id": str(chosen) if chosen is not None else None,
                            "name": chosen.name if chosen is not None else None},
                           ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:  # pragma: no cover - a read-only cache is not fatal
            pass

    # -- 重新构建金字塔 ----------------------------------------------------
    def terrain_rebuild_status(self) -> Dict[str, Any]:
        """Progress of the one background pyramid rebuild, if any."""
        with self._rebuild_lock:
            return dict(self._rebuild)

    def start_terrain_rebuild(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Re-bake the full-disk pyramid from the selected global DEM.

        The old pyramid is left in place while the new one is written, so a
        failed rebuild still leaves a working map.  On success the superseded
        caches are removed and the service reopens the new product.
        """
        wanted = request.get("id")
        if wanted in (None, "", "auto"):
            source = moonlib.preferred_dem() or self._dem_source
        else:
            candidate = Path(str(wanted)).expanduser().resolve()
            available = {
                path.resolve() for path, _km in moonlib.discover_dem_sources()
            }
            if candidate not in available:
                raise moonlib.MoonlibError(
                    f"数据源不在可用列表里：{candidate.name}"
                )
            source = candidate
        if source is None:
            raise moonlib.MoonlibError("没有可用于重建金字塔的全球 DEM")
        source = Path(source).expanduser().resolve()
        available = {
            path.resolve() for path, _km in moonlib.discover_dem_sources()
        }
        if source not in available:
            raise moonlib.MoonlibError(f"DEM 已不在可用列表里：{source.name}")
        with self._rebuild_lock:
            if self._rebuild.get("running"):
                return dict(self._rebuild)
            started = time.time()
            self._rebuild = {
                "running": True, "fraction": 0.0, "message": "准备重建…",
                "error": "", "source": str(source), "source_name": source.name,
                "started": started, "finished": None, "seconds": 0.0,
            }
        thread = threading.Thread(
            target=self._terrain_rebuild_worker, args=(source,),
            name="terrain-rebuild", daemon=True,
        )
        thread.start()
        return self.terrain_rebuild_status()

    def _terrain_rebuild_worker(self, source: Path) -> None:
        started = time.time()
        try:
            sources = moonlib.terrain.find_sources(dem=source)
            albedo_detail = _disk_albedo_detail(source)

            def progress(fraction: Any, message: Any) -> None:
                with self._rebuild_lock:
                    try:
                        value = float(fraction)
                    except (TypeError, ValueError):
                        value = 0.0
                    self._rebuild["fraction"] = max(0.0, min(1.0, value))
                    self._rebuild["message"] = str(message or "")

            moonlib.terrain.rebuild_terrain_cache(
                sources, albedo_detail=albedo_detail, progress=progress,
            )
            self._remember_source(source)
            self._remember_pyramid(source)
            moonlib.set_preferred_dem(source)
            with self._lock:
                self._dem_source = source
            # reload_terrain re-picks the product with a baked pyramid; only
            # the new one is left, so this reopens exactly what was baked.
            self.reload_terrain()
            with self._lock:
                self._dem_source = source
                self._terrain = None
            with self._rebuild_lock:
                self._rebuild.update({
                    "running": False, "fraction": 1.0, "message": "完成",
                    "error": "", "finished": time.time(),
                    "seconds": round(time.time() - started, 1),
                })
        except Exception as error:  # noqa: BLE001 - reported to the page
            with self._rebuild_lock:
                self._rebuild.update({
                    "running": False, "message": "重建失败",
                    "error": f"{type(error).__name__}: {error}",
                    "finished": time.time(),
                    "seconds": round(time.time() - started, 1),
                })

    @staticmethod
    def _catalogue_stamp() -> Tuple[Tuple[str, int, int], ...]:
        """Identity of the three editable catalogue files, for hot reloads."""
        data = Path(moonlib.__file__).resolve().parent / "data"
        stamp = []
        for name in ("lunar_features.csv", "lunar_nomenclature.csv",
                     "lunar100.csv"):
            path = data / name
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp.append((name, stat.st_mtime_ns, stat.st_size))
        return tuple(stamp)

    def catalogue(self) -> Tuple[Any, ...]:
        """Named landforms, reloaded when a catalogue file changes."""
        with self._lock:
            return self._catalogue_locked()

    def _catalogue_locked(self) -> Tuple[Any, ...]:
        stamp = self._catalogue_stamp()
        if self._catalogue is None or stamp != self._catalogue_stamp_cache:
            self._catalogue = moonlib.annotation_catalogue()
            self._catalogue_stamp_cache = stamp
            self._feature_index = None
        return self._catalogue

    def view(self, when_utc: str, site: moonlib.Observer,
             earth_albedo: float = 0.0, viewpoint: str = "earth"):
        return self.report(when_utc, site, earth_albedo, viewpoint)["view"]

    def report(self, when_utc: str, site: moonlib.Observer,
               earth_albedo: float = 0.0, viewpoint: str = "earth"
               ) -> Dict[str, Any]:
        """Geometry plus the full moon_report, cached together.

        The report includes rise, transit and set, which are found by root
        solving and are far too slow to redo on every keystroke; the page asks
        for it on each change, so it is cached against the same key.

        A non-default Earth albedo is part of that key rather than a detail of
        the render: it is read once, while the view is built, so two albedos are
        two views -- and the earthshine the frame reports has to be the one it
        was drawn with.  The viewpoint is part of the key for the same reason:
        a far-side frame and a near-side frame are different views of the same
        instant, and must not hand each other's geometry back.
        """
        key = (
            str(when_utc),
            round(site.lat, 6),
            round(site.lon, 6),
            round(float(earth_albedo or 0.0), 6),
            str(viewpoint),
        )
        with self._lock:
            cached = self._views.get(key)
        if cached is None:
            view = moonlib.view_geometry(
                site, when_utc, earth_albedo=earth_albedo or None,
                viewpoint=viewpoint,
            )
            try:
                report = moonlib.moon_report(site, when_utc).to_dict()
            except Exception:  # pragma: no cover - the report is a nicety
                report = {}
            cached = {"view": view, "report": report}
            with self._lock:
                if len(self._views) > 64:
                    self._views.clear()
                self._views[key] = cached
        return cached

    def moon_info(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Instantaneous age, phase and libration for a few instants.

        裸眼3D's information box changes on every keystroke in its two time
        fields.  Rendering a disk to answer that would be absurd, and the full
        report solves rise/set as well; this is only the state the box shows.
        """
        when = request.get("when") or {}
        site = parse_observer(when)
        raw_times = request.get("times")
        if not isinstance(raw_times, list) or not raw_times:
            raw_times = [when.get("at")]
        items = []
        for entry in raw_times[:8]:
            at = entry.get("at") if isinstance(entry, dict) else entry
            state = moonlib.moon_state(site, at or None)
            phase = state.phase
            # The two naked-eye stations differ mainly in their topocentric
            # libration; the geocentric value would make the two info rows
            # look identical even though the pictures are not.
            view = moonlib.view_geometry(site, at or None)
            items.append({
                "when_utc": state.when_utc.isoformat(),
                "age_days": float(phase.age_days),
                "phase_angle_deg": float(view.phase_angle_deg),
                "illumination_percent": float(view.illuminated_percent),
                "phase_name_zh": str(phase.name_zh),
                "phase_name_en": str(phase.name_en),
                "libration_lon_deg": float(view.libration_lon_deg),
                "libration_lat_deg": float(view.libration_lat_deg),
                "distance_km": float(view.distance_km),
            })
        return {
            "tz_offset_hours": _tz_offset(request),
            "observer": site.as_dict(),
            "items": items,
        }

    def moon_report(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Full Moon readout for one instant, without rendering a frame.

        The calculator's left pane is the same information the main page's
        月球信息 column shows.  It needs the report (rise/transit/set and the
        phase/libration state), not a picture, so this is the cached report
        path with the view summary attached and no render slot involved.
        """
        when = request.get("when") or {}
        site = parse_observer(when)
        viewpoint = parse_viewpoint(request)
        cached = self.report(
            when.get("at") or None, site, viewpoint=viewpoint,
        )
        geometry = moonlib.view_summary(cached["view"])
        render_view = _manual_light_view(cached["view"], request)
        if render_view is not cached["view"]:
            geometry["render_sun"] = _render_sun(render_view)
        geometry["report"] = cached["report"]
        geometry["phase_events"] = _neighboring_phases(cached["view"].when_utc)
        geometry["utc_offset_hours"] = _tz_offset(request)
        try:
            geometry["lunar"] = moonlib.chinese_lunar_date(
                geometry["when_utc"]).as_dict()
        except Exception:  # pragma: no cover - a display nicety
            geometry["lunar"] = None
        return {"geometry": geometry, "tz_offset_hours": _tz_offset(request)}

    def calculator(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """One calculator sentence: find the instants that satisfy it."""
        when = request.get("when") or {}
        site = parse_observer(when)
        query = request.get("query") or {}
        if query.get("target") == "landform_window":
            start, end = query.get("start"), query.get("end")
            if not start or not end:
                raise moonlib.MoonlibError("请指定地貌观测窗口的起止时间。")
            point = query.get("point")
            if point is not None:
                lon, lat = _ground_pair(point, "手动标注点")
                diameter = _opt_f(point, "diameter_km")
                if point.get("diameter_km") is not None and (diameter is None or diameter <= 0):
                    raise moonlib.MoonlibError("标注点直径须为正数。")
                return point_observing_windows(site, lat, lon, start, end, diameter_km=diameter)
            name = str(query.get("feature") or "").strip().casefold()
            feature = next((item for item in self.catalogue()
                            if name and name in (item.name_en.casefold(), item.name_zh.casefold())), None)
            if feature is None:
                raise moonlib.MoonlibError("请指定地貌库中的地貌。")
            return landform_windows(site, feature, start, end)
        result = moonlib.search_conditions(
            site,
            when.get("at") or None,
            direction=str(query.get("direction") or "next"),
            target=str(query.get("target") or "age"),
            mode=str(query.get("mode") or "same"),
            span_value=query.get("span_value"),
            span_unit=str(query.get("span_unit") or "month"),
            error=query.get("error"),
            phase_deg=query.get("phase_deg"),
        )
        result["tz_offset_hours"] = _tz_offset(request)
        result["observer"] = site.as_dict()
        return result

    def ephemeris(self) -> Dict[str, Any]:
        """The loaded SPICE ephemeris and the custom files on disk."""
        return moonlib.ephemeris_state()

    def set_ephemeris(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Switch DE440 / DE441 / one local .bsp and reload the kernel pool.

        A running animation is refused rather than allowed to mix two kernel
        pools halfway through its frames; the cached view/report answers are
        dropped so the next request is computed against the new ephemeris.
        """
        if self._animation_cancel is not None:
            raise moonlib.MoonlibError("动画正在运行，先终止动画再切换星历。")
        mode = str(request.get("mode") or "recent")
        result = moonlib.switch_ephemeris(mode, request.get("file"))
        with self._lock:
            self._views.clear()
        return result

    def limits(self) -> Dict[str, Any]:
        """What the page may ask for, so it can promise the same numbers."""
        cpu_count = os.cpu_count() or 1
        return {
            "preview_px": MAX_PREVIEW_PX,
            "disk_preview": self.disk_preview_modes(),
            "output_px": MAX_OUTPUT_PX,
            "disk_px": MAX_DISK_PX,
            "min_px": MIN_PX,
            "terrain_km_per_px": terrain_km_per_px(),
            # Published so the page scales the rim threshold with everything
            # else when it asks for a plan at the export resolution, instead of
            # carrying its own copy of the number.
            "label_outline_px": DEFAULT_OUTLINE_RADIUS_PX,
            # The animation's frame ceiling, so the page can say "this will be
            # refused" before the reader spends a press finding out.
            "animation_max_frames": ANIMATION_MAX_FRAMES,
            # The page's 并行数 field must not promise more threads than the
            # host can run, and the renderer clamps to the same number.
            "cpu_count": cpu_count,
            "auto_band_workers": _band_workers(cpu_count),
            # The page prints this in its header, so "which build is this?" has
            # an answer without opening a terminal.
            "version": moonlib.__version__,
        }

    # -- sky chart ------------------------------------------------------
    def sky(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Moon and Sun tracks in azimuth/elevation for the sky window.

        The page draws the chart itself, so this returns samples rather than a
        picture: it is the same ``az_el`` the library's matplotlib figure uses,
        but every point can then be labelled, connected and re-ranged by the
        reader without asking the server again.

        The window is centred on the page's own instant and is *symmetric* --
        ``span_hours`` is the half-width.  Samples are returned in UTC because
        the page already owns the offset it displays them in.
        """
        when = request.get("when") or {}
        site = parse_observer(when)
        span = _f(request, "span_hours", 4.0)
        if not 0.25 <= span <= 24.0:
            raise moonlib.MoonlibError(
                f"天空图的时间跨度必须在 ±0.25–±24 小时之间（收到 ±{span:g}）。"
            )
        step = _f(request, "step_seconds", 120.0)
        if not 10.0 <= step <= 3600.0:
            raise moonlib.MoonlibError(
                f"天空图的采样间隔必须在 10–3600 秒之间（收到 {step:g}）。"
            )
        count = int(round(2.0 * span * 3600.0 / step)) + 1
        if count > 4000:
            raise moonlib.MoonlibError(
                "天空图的采样点太多（"
                f"{count} 个）；请加大采样间隔或缩短时间跨度。"
            )

        anchor = when.get("at") or None
        anchor_utc = moonlib.as_utc(anchor) if anchor else moonlib.utc_now()
        anchor_et = moonlib.to_et(anchor_utc)
        geometry = crescent_geometry(anchor_et, site)
        start_et = anchor_et - span * 3600.0
        samples = []
        for index in range(count):
            et = start_et + index * step
            moon = moonlib.az_el("MOON", et, site)
            sun = moonlib.az_el("SUN", et, site)
            samples.append({
                "when_utc": moonlib.to_utc(et).isoformat(),
                "moon_azimuth_deg": float(moon.azimuth_deg),
                "moon_elevation_deg": float(moon.elevation_deg),
                "sun_azimuth_deg": float(sun.azimuth_deg),
                "sun_elevation_deg": float(sun.elevation_deg),
            })

        moon_at = moonlib.az_el("MOON", anchor_et, site)
        sun_at = moonlib.az_el("SUN", anchor_et, site)
        return {
            "when_utc": anchor_utc.isoformat(),
            "site": site.as_dict(),
            "tz_offset_hours": _tz_offset(request),
            "span_hours": float(span),
            "step_seconds": float(step),
            "samples": samples,
            "moon": {
                "azimuth_deg": float(moon_at.azimuth_deg),
                "elevation_deg": float(moon_at.elevation_deg),
                "range_km": float(moon_at.range_km),
            },
            "sun": {
                "azimuth_deg": float(sun_at.azimuth_deg),
                "elevation_deg": float(sun_at.elevation_deg),
                "range_km": float(sun_at.range_km),
            },
            "geometry": {
                "elongation_deg": float(geometry.elongation_deg),
                "illumination_percent_geo": float(
                    geometry.illumination_percent_geo
                ),
                "illumination_percent_topo": float(
                    geometry.illumination_percent_topo
                ),
                "phase_angle_geo_deg": float(geometry.phase_angle_geo_deg),
                "moon_age_days": float(geometry.moon_age_days),
                "angular_diameter_arcsec": float(geometry.angular_diameter_arcsec),
                "crescent_width_arcsec": float(geometry.crescent_width_arcsec),
                "bright_limb_angle_deg": float(geometry.bright_limb_angle_deg),
            },
            # The Moon's marker in the chart is a picture of the body, so it
            # has to know when the body is inside the Earth's shadow.  The
            # state is at the chart's own instant, not at the main page's.
            "eclipse": moonlib.eclipse_state(anchor_et).to_dict(),
            # One point and a name per planet: the chart draws them itself, so
            # the server only has to say where and how big.
            "planets": moonlib.planet_sky_positions(anchor_et, site),
        }

    # -- the planet's path across the Moon, for 显示掩星 ----------------
    def planet_track(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """The apparent track of one planet across the disc, for one instant.

        ``when`` is the instant the page is showing; the track itself is drawn
        by projecting the returned sky directions through the page's own camera,
        so the two can never disagree about where a point lands.  ``start`` and
        ``end`` are the caller's range: 显示掩星 pads the contact window by ten
        minutes on each side for the time scale along the track.
        """
        when = request.get("when") or {}
        site = parse_observer(when)
        key = str(request.get("planet") or "").strip()
        if not key:
            raise moonlib.MoonlibError("显示掩星需要指定行星。")
        start = str(request.get("start") or "").strip()
        end = str(request.get("end") or "").strip()
        if not start or not end:
            raise moonlib.MoonlibError("显示掩星需要掩星事件的起止时间。")
        at = when.get("at") or None
        display = at or moonlib.utc_now().isoformat()
        samples = int(max(8, min(721, _f(request, "samples", 181.0))))
        return moonlib.planet_track(
            key, site, start, end, display, samples=samples,
        )

    # -- experimental: the Sun from a lunar surface point ---------------
    def surface_sun(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """The Sun's local altitude and azimuth at one selenographic point."""
        when = request.get("when") or {}
        site = parse_observer(when)
        lon = _f(request, "moon_lon", 0.0)
        lat = _f(request, "moon_lat", 0.0)
        start = str(request.get("start") or "").strip()
        end = str(request.get("end") or "").strip()
        if not start or not end:
            raise moonlib.MoonlibError("月面太阳高度需要开始与结束时间。")
        step = max(1.0, min(1440.0, _f(request, "step_minutes", 10.0)))
        rows = moonlib.lunar_surface_solar_series(
            lon, lat, start, end, step_minutes=step, observer=site
        )
        return {
            "kind": "surface_sun",
            "site": site.as_dict(),
            "tz_offset_hours": _tz_offset(request),
            "moon_lon": lon,
            "moon_lat": lat,
            "start": start,
            "end": end,
            "step_minutes": step,
            "samples": [row.to_dict() for row in rows],
        }

    # -- curve window ---------------------------------------------------
    def curve(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Samples for the curve window's two charts.

        ``moon8`` returns a synodic month of the Moon's right ascension and
        declination at one fixed *local clock reading*: the lunar counterpart of
        the solar analemma.  ``earthshine`` returns the night-side magnitude as
        a function of phase angle, computed on a dense grid so the page can plot
        it against either phase angle or illuminated fraction without another
        round trip.
        """
        kind = str(request.get("kind") or "moon8").strip().lower()
        when = request.get("when") or {}
        site = parse_observer(when)
        offset = _tz_offset(request)
        zone = timezone(timedelta(hours=offset))

        if kind in ("moon8", "moon_analemma", "lunar_analemma"):
            raw_start = str(request.get("start") or "").strip()
            if raw_start:
                try:
                    start_day = datetime.fromisoformat(raw_start).date()
                except ValueError as exc:
                    raise moonlib.MoonlibError(
                        f"曲线图的起始日期无法解析：{raw_start!r}"
                    ) from exc
            else:
                start_day = moonlib.as_utc(
                    when.get("at") or moonlib.utc_now()
                ).astimezone(zone).date()
            hour = int(max(0, min(23, _f(request, "hour", 21))))
            minute = int(max(0, min(59, _f(request, "minute", 0))))
            days = int(round(max(1.0, min(366.0, _f(request, "days", 30.0)))))
            drift = max(0.0, min(120.0, _f(request, "drift_minutes", 50.47)))
            start_local = datetime(
                start_day.year, start_day.month, start_day.day, tzinfo=zone
            )
            end_local = start_local + timedelta(days=days)
            local_site = site.with_timezone(zone)
            from moonlib.analemma import lunar_analemma

            points = lunar_analemma(
                local_site, start_local, end_local,
                local_hour=hour, local_minute=minute,
                drift_minutes=drift,
            )
            rows = [point.to_dict() for point in points]
            # Extremes are a caption, not a second computation: every point is
            # already in hand.
            dec_values = [row["declination_deg"] for row in rows]
            ra_values = [row["ra_hours"] for row in rows]
            az_values = [row["azimuth_deg"] for row in rows]
            el_values = [row["elevation_deg"] for row in rows]
            return {
                "kind": "moon8",
                "site": local_site.as_dict(),
                "tz_offset_hours": offset,
                "start_utc": start_local.astimezone(timezone.utc).isoformat(),
                "end_utc": end_local.astimezone(timezone.utc).isoformat(),
                "local_hour": hour,
                "local_minute": minute,
                "days": days,
                "drift_minutes": drift,
                "samples": rows,
                "extremes": {
                    "ra_min_hours": min(ra_values) if ra_values else None,
                    "ra_max_hours": max(ra_values) if ra_values else None,
                    "declination_min_deg": min(dec_values) if dec_values else None,
                    "declination_max_deg": max(dec_values) if dec_values else None,
                    "azimuth_min_deg": min(az_values) if az_values else None,
                    "azimuth_max_deg": max(az_values) if az_values else None,
                    "elevation_min_deg": min(el_values) if el_values else None,
                    "elevation_max_deg": max(el_values) if el_values else None,
                },
            }

        if kind in ("sun8", "solar_analemma", "sun_analemma"):
            raw_start = str(request.get("start") or "").strip()
            if raw_start:
                try:
                    start_day = datetime.fromisoformat(raw_start).date()
                except ValueError as exc:
                    raise moonlib.MoonlibError(
                        f"曲线图的起始日期无法解析：{raw_start!r}"
                    ) from exc
            else:
                start_day = moonlib.as_utc(
                    when.get("at") or moonlib.utc_now()
                ).astimezone(zone).date()
            hour = int(max(0, min(23, _f(request, "hour", 12))))
            minute = int(max(0, min(59, _f(request, "minute", 0))))
            days = int(round(max(1.0, min(366.0, _f(request, "days", 365.0)))))
            start_local = datetime(
                start_day.year, start_day.month, start_day.day, tzinfo=zone
            )
            end_local = start_local + timedelta(days=days)
            local_site = site.with_timezone(zone)
            from moonlib.analemma import solar_analemma

            points = solar_analemma(
                local_site, start_local, end_local,
                local_hour=hour, local_minute=minute,
            )
            rows = [point.to_dict() for point in points]
            az_values = [row["azimuth_deg"] for row in rows]
            el_values = [row["elevation_deg"] for row in rows]
            dec_values = [row["declination_deg"] for row in rows]
            eot_values = [row["equation_of_time_minutes"] for row in rows]
            return {
                "kind": "sun8",
                "site": local_site.as_dict(),
                "tz_offset_hours": offset,
                "start_utc": start_local.astimezone(timezone.utc).isoformat(),
                "end_utc": end_local.astimezone(timezone.utc).isoformat(),
                "local_hour": hour,
                "local_minute": minute,
                "days": days,
                "drift_minutes": 0.0,
                "samples": rows,
                "extremes": {
                    "azimuth_min_deg": min(az_values) if az_values else None,
                    "azimuth_max_deg": max(az_values) if az_values else None,
                    "elevation_min_deg": min(el_values) if el_values else None,
                    "elevation_max_deg": max(el_values) if el_values else None,
                    "declination_min_deg": min(dec_values) if dec_values else None,
                    "declination_max_deg": max(dec_values) if dec_values else None,
                    "equation_of_time_min_minutes": min(eot_values) if eot_values else None,
                    "equation_of_time_max_minutes": max(eot_values) if eot_values else None,
                },
            }

        if kind in ("altitude", "diameter", "libration", "geometry",
                    "moon_altitude", "apparent_diameter", "libration_curve",
                    "moon_geometry"):
            raw_start = str(request.get("start") or "").strip()
            if raw_start:
                try:
                    start_day = datetime.fromisoformat(raw_start).date()
                except ValueError as exc:
                    raise moonlib.MoonlibError(
                        f"曲线图的起始日期无法解析：{raw_start!r}"
                    ) from exc
            else:
                start_day = moonlib.as_utc(
                    when.get("at") or moonlib.utc_now()
                ).astimezone(zone).date()
            hour = int(max(0, min(23, _f(request, "hour", 0))))
            minute = int(max(0, min(59, _f(request, "minute", 0))))
            days = int(round(max(1.0, min(366.0, _f(request, "days", 30.0)))))
            step_minutes = int(round(max(
                1.0, min(1440.0, _f(request, "step_minutes", 120.0))
            )))
            # A year of hourly samples is a request for a year, not for a
            # million points: widen the stride rather than refuse the range.
            max_samples = 2400
            wanted = int(math.ceil(days * 1440.0 / step_minutes))
            if wanted > max_samples:
                step_minutes = int(math.ceil(days * 1440.0 / max_samples))
            start_local = datetime(
                start_day.year, start_day.month, start_day.day,
                hour, minute, tzinfo=zone,
            )
            end_local = start_local + timedelta(days=days)
            start_utc = start_local.astimezone(timezone.utc)
            local_site = site.with_timezone(zone)
            from moonlib.moon import moon_state

            rows = []
            cursor = start_local
            while cursor < end_local:
                when_utc = cursor.astimezone(timezone.utc)
                state = moon_state(local_site, when_utc)
                rows.append({
                    "when_utc": when_utc.isoformat(),
                    "local_time": when_utc.astimezone(zone).strftime(
                        "%Y-%m-%d %H:%M:%S %Z"
                    ),
                    "elapsed_hours": (when_utc - start_utc).total_seconds() / 3600.0,
                    "day_of_year": cursor.timetuple().tm_yday,
                    "month": cursor.month,
                    "phase_angle_deg": float(state.phase.phase_angle_geo_deg),
                    "illumination_percent": float(
                        state.phase.illuminated_percent_geo
                    ),
                    "waxing": bool(state.phase.waxing),
                    "azimuth_deg": float(state.azimuth_deg),
                    "elevation_deg": float(state.elevation_deg),
                    "angular_diameter_arcsec": float(
                        state.angular_diameter_arcsec
                    ),
                    "angular_diameter_deg": float(state.angular_diameter_deg),
                    "distance_km": float(state.topo_distance_km),
                    "libration_lon_deg": float(
                        state.libration.libration_lon_deg
                    ),
                    "libration_lat_deg": float(
                        state.libration.libration_lat_deg
                    ),
                })
                cursor += timedelta(minutes=step_minutes)

            def _range(key: str):
                values = [row[key] for row in rows]
                return (min(values), max(values)) if values else (None, None)

            elevations = _range("elevation_deg")
            azimuths = _range("azimuth_deg")
            diameters = _range("angular_diameter_arcsec")
            lon = _range("libration_lon_deg")
            lat = _range("libration_lat_deg")
            phases = _range("phase_angle_deg")
            return {
                "kind": (
                    "geometry" if kind in ("geometry", "moon_geometry")
                    else "altitude" if kind in ("altitude", "moon_altitude")
                    else "diameter" if kind in (
                        "diameter", "apparent_diameter"
                    ) else "libration"
                ),
                "site": local_site.as_dict(),
                "tz_offset_hours": offset,
                "start_utc": start_utc.isoformat(),
                "end_utc": end_local.astimezone(timezone.utc).isoformat(),
                "local_hour": hour,
                "local_minute": minute,
                "days": days,
                "step_minutes": step_minutes,
                "drift_minutes": 0.0,
                "samples": rows,
                "extremes": {
                    "elevation_min_deg": elevations[0],
                    "elevation_max_deg": elevations[1],
                    "azimuth_min_deg": azimuths[0],
                    "azimuth_max_deg": azimuths[1],
                    "angular_diameter_min_arcsec": diameters[0],
                    "angular_diameter_max_arcsec": diameters[1],
                    "libration_lon_min_deg": lon[0],
                    "libration_lon_max_deg": lon[1],
                    "libration_lat_min_deg": lat[0],
                    "libration_lat_max_deg": lat[1],
                    "phase_angle_min_deg": phases[0],
                    "phase_angle_max_deg": phases[1],
                },
            }

        if kind in ("earthshine", "ashen", "earthshine_relation"):
            earth = _earthshine(request.get("earthshine"))
            model = _curve_earth_model(request, earth["earth_geometric_albedo"])
            anchor = moonlib.as_utc(when.get("at") or moonlib.utc_now())
            view = self.view(anchor.isoformat(), site, model["albedo"])
            phase_angles = np.linspace(180.0, 0.0, 361)
            rows = moonlib.moonview.earthshine_relation(
                phase_angles,
                distance_km=view.distance_km,
                earth_distance_km=view.earth_distance_km,
                earth_albedo=model["albedo"],
                earth_phase_model=model["phase"],
                earth_phase_g=model["g"],
            )
            current = moonlib.moonview.earthshine_relation(
                [view.phase_angle_deg],
                distance_km=view.distance_km,
                earth_distance_km=view.earth_distance_km,
                earth_albedo=model["albedo"],
                earth_phase_model=model["phase"],
                earth_phase_g=model["g"],
            )[0]
            return {
                "kind": "earthshine",
                "site": site.as_dict(),
                "tz_offset_hours": offset,
                "when_utc": anchor.isoformat(),
                "earth_model": model["key"],
                "earth_model_label": model["label"],
                "earth_phase_model": model["phase"],
                "earth_phase_g": model["g"],
                "earth_geometric_albedo": model["albedo"],
                "distance_km": float(view.distance_km),
                "earth_distance_km": float(view.earth_distance_km),
                "samples": rows,
                "current": current,
            }

        raise moonlib.MoonlibError(
            f"未知的曲线图类型 {kind!r}；可用 moon8（月亮8字）、sun8（太阳8字）、"
            "earthshine（地照）、geometry（月球几何量）、altitude（高度）、"
            "diameter（视直径）或 libration（天平动）。"
        )

    # -- full disk ------------------------------------------------------
    def cancel(self) -> Dict[str, Any]:
        """Stop the frame that is being marched, if there is one.

        The page calls this when the reader presses 终止.  Without it the abort
        only closed the request: the server marched the whole frame anyway, and
        two presses left two abandoned renders holding memory and pinning the
        CPU until somebody killed the process.
        """
        running = self._render_lock.locked()
        self._cancel_event.set()
        return {"cancelled": bool(running), "rendering": bool(running)}

    @contextmanager
    def _rendering(self):
        """A fresh cancel flag for the frame about to start.

        Replaced rather than cleared: a cancel that arrives just after one frame
        ends belongs to that frame, and must not stop the next one.

        Yields the new event so a long job -- the animation, which renders many
        frames -- can hold on to *its own* flag instead of reading the attribute
        again later, by which time a second render may have replaced it.
        """
        self._cancel_event = threading.Event()
        yield self._cancel_event

    def _take_render_slot(self, waited: Optional[float] = None) -> None:
        """Take the one ray-march slot, waiting a little for a cancelled frame.

        The page asks for a frame, the reader presses 终止 because it is slow,
        and presses again -- without one slot at a time the abandoned marches
        keep running beside the new one and the process ends up holding several
        frames' worth of memory with nothing to show for it.

        But 终止 cannot be instant: a band is traced as one vectorised block, so
        the frame stops at the end of the band it is *in*, which at 3000 px is a
        few seconds.  Refusing the next request in that window is what made
        "stop, then start again" two gestures with an error between them, so
        this waits for the handover instead.  The wait is bounded: a render that
        is genuinely stuck still has to report itself rather than hang the page.
        """
        if not self._cancel_event.is_set():
            # Nothing has been stopped, so this is a second frame being asked
            # for while the first one is still going: say so rather than queue
            # it behind a render nobody has given up on.
            if self._render_lock.acquire(blocking=False):
                return
            raise moonlib.MoonlibError(
                "上一张还在渲染。等它结束（或稍等几秒）再试；要停它就按「终止」。"
            )
        seconds = _RENDER_HANDOVER_SECONDS if waited is None else float(waited)
        # A short poll rather than `acquire(timeout=...)`, so the deadline and
        # the message about it are one thing in one place.
        deadline = time.monotonic() + seconds
        while True:
            if self._render_lock.acquire(blocking=False):
                return
            if time.monotonic() >= deadline:
                raise moonlib.MoonlibError(
                    "上一张还在渲染，而且没有响应「终止」。等它结束再试，"
                    "或者重启一下服务。"
                )
            time.sleep(0.05)

    @contextmanager
    def _render_slot(self):
        """One ray march at a time; see :meth:`_take_render_slot`."""
        self._take_render_slot()
        try:
            yield
        finally:
            self._render_lock.release()

    def globe_texture(self, request: Dict[str, Any], width: int) -> bytes:
        """A low-resolution equirectangular Moon for the 3D preview.

        This is deliberately not a ray march: the client only uses it at low
        zoom, and a 1024x512 shaded texture is a few hundred kilobytes.  The
        texture is rebuilt when the Sun direction changes and cached by width
        and subsolar vector, so rotating the globe costs no server work at all.
        """
        width = max(512, min(2048, int(width)))
        height = width // 2
        when = request.get("when") or {}
        site = parse_observer(when)
        view = self.view(
            when.get("at") or None, site,
            _earthshine(request.get("earthshine"))["earth_geometric_albedo"],
            parse_viewpoint(request),
        )
        view = _manual_light_view(view, request)
        key = (
            width,
            round(float(view.sun_direction[0]), 4),
            round(float(view.sun_direction[1]), 4),
            round(float(view.sun_direction[2]), 4),
        )
        with self._lock:
            cached = self._texture_cache.get(key)
        if cached is not None:
            return cached

        terrain = self.terrain()
        lon = np.linspace(-180.0, 180.0, width, endpoint=False) + 180.0 / width
        lat = 90.0 - (np.arange(height, dtype=np.float64) + 0.5) / height * 180.0
        lon_grid, lat_grid = np.meshgrid(lon, lat)
        radius_km = float(terrain.reference_radius_km)
        km_per_px = math.radians(360.0 / width) * radius_km
        try:
            level = int(terrain.dem.level_for_ground_scale(km_per_px))
        except Exception:
            level = 0
        level = max(0, min(level, int(getattr(terrain.dem, "n_levels", level + 1)) - 1))
        heights = np.asarray(
            terrain.dem.sample(lon_grid, lat_grid, level), dtype=np.float64
        )
        if heights.shape != lon_grid.shape:  # pragma: no cover - defensive
            heights = np.broadcast_to(heights, lon_grid.shape).astype(np.float64)
        heights = np.where(np.isfinite(heights), heights, np.nanmin(heights))

        d_lon = 360.0 / width
        d_lat = 180.0 / height
        east = np.asarray(terrain.dem.sample(lon_grid + d_lon, lat_grid, level),
                          dtype=np.float64)
        west = np.asarray(terrain.dem.sample(lon_grid - d_lon, lat_grid, level),
                          dtype=np.float64)
        north = np.asarray(terrain.dem.sample(lon_grid, lat_grid + d_lat, level),
                           dtype=np.float64)
        south = np.asarray(terrain.dem.sample(lon_grid, lat_grid - d_lat, level),
                           dtype=np.float64)
        cos_lat = np.maximum(np.cos(np.radians(lat_grid)), 0.02)
        dx_km = math.radians(d_lon) * radius_km * cos_lat
        dy_km = math.radians(d_lat) * radius_km
        slope_east = (east - west) / (2.0 * dx_km)
        slope_north = (north - south) / (2.0 * dy_km)
        norm = np.sqrt(slope_east * slope_east + slope_north * slope_north + 1.0)
        normal_east = -slope_east / norm
        normal_north = -slope_north / norm
        normal_up = 1.0 / norm

        sx, sy, sz = (float(value) for value in view.sun_direction)
        lon_r = np.radians(lon_grid)
        lat_r = np.radians(lat_grid)
        light_east = -np.sin(lon_r) * sx + np.cos(lon_r) * sy
        light_north = (
            -np.sin(lat_r) * np.cos(lon_r) * sx
            - np.sin(lat_r) * np.sin(lon_r) * sy
            + np.cos(lat_r) * sz
        )
        light_up = (
            np.cos(lat_r) * np.cos(lon_r) * sx
            + np.cos(lat_r) * np.sin(lon_r) * sy
            + np.sin(lat_r) * sz
        )
        direct = (
            normal_east * light_east
            + normal_north * light_north
            + normal_up * light_up
        )
        shade = np.clip(0.10 + 1.04 * np.maximum(direct, 0.0), 0.0, 1.15)

        colors = None
        if terrain.albedo is not None:
            try:
                colors = np.asarray(
                    terrain.albedo_rgb(lon_grid, lat_grid, level), dtype=np.float64
                )
            except Exception:
                colors = None
        if colors is not None and colors.shape[-1] >= 3:
            base = np.clip(colors[..., :3], 0.0, 1.0) ** 0.45
            base = np.clip(base * 1.22, 0.0, 1.0)
        else:
            grey = np.clip(
                0.55 + 0.55 * (heights - float(np.mean(heights))) / 8.0,
                0.15, 1.0,
            )
            base = np.repeat(grey[..., None], 3, axis=-1)
        rgb = np.clip(base * shade[..., None], 0.0, 1.0)
        rgb = rgb * 0.92 / (1.0 + 0.18 * rgb)
        png = encode_png(rgb)
        with self._lock:
            self._texture_cache[key] = png
            while len(self._texture_cache) > 6:
                self._texture_cache.pop(next(iter(self._texture_cache)))
        return png

    def disk(self, request: Dict[str, Any], width: int, samples: int,
             shadow_steps: int,
             cancel: Optional[Callable[[], bool]] = None,
             uncapped: bool = False,
             ) -> Tuple[Any, Dict[str, Any]]:
        _check_disk_cancelled(cancel)
        if not uncapped and int(width) > MAX_DISK_PX:
            raise moonlib.MoonlibError(
                f"整月面最大 {MAX_DISK_PX} px（收到 {int(width)}）——"
                "再往上地形数据已经没有更多细节了。"
            )
        if int(width) < MIN_PX:
            raise moonlib.MoonlibError(
                f"整月面最小 {MIN_PX} px（收到 {int(width)}）。"
            )
        when = request.get("when") or {}
        site = parse_observer(when)
        viewpoint = parse_viewpoint(request)
        earth = _earthshine(request.get("earthshine"))
        # The albedo describes the Earth, not the switch: a frame drawn with
        # earthshine off still reports the truth about the sky it was taken in.
        view = self.view(
            when.get("at") or None, site, earth["earth_geometric_albedo"],
            viewpoint,
        )
        render_view = _manual_light_view(view, request)
        output_width = int(width)
        preview_mode = (request.get("preview") or {}).get("mode")
        hi_scale = None
        if preview_mode in ("pyramid", "native", "upscaled"):
            native = self.disk_preview_modes()["native_px"]
            if preview_mode == "native":
                width = output_width = native
            elif preview_mode == "upscaled":
                width, output_width = min(native, MAX_PREVIEW_PX), MAX_PREVIEW_PX
            else:
                width = output_width = min(output_width, native)
        elif preview_mode == "hi":
            hi_scale = DISK_HI_SCALES.get(output_width)
            if hi_scale is None:
                raise moonlib.MoonlibError("未知的 Hi 全月面档位。")
            width = round(DISK_SCALE_KM / hi_scale)
        elif preview_mode == "hi_custom" and uncapped:
            # The dedicated Hi action requests the scale selected in simulation settings.
            hi_scale = DISK_SCALE_KM / output_width
            # The physical scale control rounds its finest preset to four decimals.
            hi_scale = max(hi_scale, terrain_km_per_px())
        transparent = _transparent_disk(request.get("large_export"))
        hdr_request = {} if transparent else request.get("hdr") or {}
        component = _component(request)
        settings = MoonRenderSettings(
            width=int(width),
            height=int(width),
            mirror=str(request.get("mirror") or "none"),
            samples_per_pixel=int(samples),
            shadow_steps=int(shadow_steps),
            band_workers=_parallel(request.get("parallel")),
            photometric_model=_optical_model(
                _light_option(request, "preview", "photometric_model")
            ),
            sun_samples=_sun_samples(_light_option(request, "preview", "sun_samples")),
            tone="srgb",
            keep_components=bool(hdr_request.get("on")) or component != "image",
            sky_ambient=_sky_ambient(_light_option(request, "preview", "sky_ambient")),
            roughness_deg=_roughness(_light_option(request, "preview", "roughness_deg")),
            surface_texture=_surface_texture(
                _light_option(request, "preview", "surface_texture")
            ),
            terrain_denoise=_terrain_denoise(
                _light_option(request, "preview", "terrain_denoise")
            ),
            **_eclipse_photo_options(request, "preview"),
            **earth,
        )
        started = time.time()
        # A preview is a request about *this* instant.  If an older render is
        # still marching -- the usual case after a page reload or a time switch
        # during a long close-up -- that frame is now stale, so stop it at its
        # next band instead of refusing the preview for the next ten minutes.
        _check_disk_cancelled(cancel)
        if request.get("preempt") and self._animation_cancel is None:
            self._cancel_event.set()
        # The slot first, then a fresh cancel flag: whether the frame holding
        # the slot was cancelled is only readable until `_rendering()` replaces
        # the flag with this frame's own, and that is what decides whether to
        # wait for the handover or refuse at once.
        with self._render_slot():
            with self._rendering() as frame_cancel:
                should_cancel = _combined_cancel(frame_cancel, cancel)
                _check_disk_cancelled(should_cancel)
                terrain = (self._disk_hi_terrain(hi_scale, should_cancel)
                           if hi_scale is not None else self.terrain())
                _check_disk_cancelled(should_cancel)
                render = moonlib.render_moon(
                    view=render_view, settings=settings, terrain=terrain, cancel=should_cancel,
                    keep_disk_alpha=transparent,
                )
        _check_disk_cancelled(should_cancel)
        geometry = moonlib.view_summary(view)
        if render_view is not view:
            geometry["render_sun"] = _render_sun(render_view)
        # The left-hand 月球信息 panel is about the real Moon in the observer's
        # sky even when the picture is the far side: rise/set/altitude have no
        # meaning for a virtual geocentric observer.  The picture's own
        # viewpoint travels in `geometry["viewpoint"]`.
        geometry["report"] = self.report(
            when.get("at") or None, site, earth["earth_geometric_albedo"],
            "earth",
        )["report"]
        if not geometry["report"]:  # pragma: no cover - fallback
            geometry["moon_altitude_deg"] = moonlib.az_el(
                "MOON", moonlib.to_et(geometry["when_utc"]), site
            ).elevation_deg
        geometry["utc_offset_hours"] = _tz_offset(request)
        # 农历: the real Chinese calendar, not the age-based approximation the
        # page used to derive.  Computed here because it needs the ephemeris,
        # and sent as a finished label so the two can never disagree.
        try:
            geometry["lunar"] = moonlib.chinese_lunar_date(
                geometry["when_utc"]).as_dict()
        except Exception:  # pragma: no cover - a display nicety
            geometry["lunar"] = None
        geometry["render_seconds"] = time.time() - started
        geometry["phase_events"] = _neighboring_phases(render.view.when_utc)
        geometry["disk_radius_fraction"] = 0.5 * settings.disk_fraction
        geometry["image_width"] = output_width
        geometry["bands"] = int(render.stats.get("bands", 1))
        geometry["band_workers"] = int(render.stats.get("band_workers", 1))
        # Whether skylight was on, and how much of the sky the shadowed pixels
        # could see: the page reports the term rather than assuming it is dark.
        for key in ("sky_ambient", "sky_samples", "sky_visibility_mean",
                    "sky_visibility_min", "sky_ambient_pixels", "roughness_deg",
                    "mean_sunlit_radiance", "peak_sunlit_radiance"):
            if key in render.stats:
                geometry[key] = render.stats[key]
        # What the frame was actually drawn with: the earthshine ratio moves by
        # two orders of magnitude over a lunation, and the page captions the
        # picture with these numbers rather than re-deriving them.
        geometry["earthshine"] = _earthshine_stats(render.stats)
        # The HDR gain map, when the page is going to save one.  It is computed
        # here, at the size the picture was rendered, because it is a statement
        # about the *scene*: the display image is a tone map of the same frame,
        # and only the renderer has both.
        _check_disk_cancelled(should_cancel)
        if hdr_request.get("on"):
            stops = float(_f(hdr_request, "stops", 3.0))
            gamma = float(_f(hdr_request, "gamma", 1.0))
            # The pair must be built from the *same* picture the caller gets
            # back, exposure included: a component save is metered on its own
            # range, and pairing it with the whole frame's exposure would put
            # the gain map on a different white than the base under it.
            source = render if component == "image" else _ExposedRender(
                _component_image(render, component),
                _component_linear(render, component),
                _component_eclipse_strength(render, component),
            )
            sdr, high = moonlib.sdr_hdr_pair(source, stops=stops)
            _check_disk_cancelled(should_cancel)
            gains = moonlib.gain_map(sdr, high, stops=stops, gamma=gamma)
            _check_disk_cancelled(should_cancel)
            if isinstance(request.get("large_export"), dict):
                geometry["export_gain"] = gains
            else:
                gain_data = gains.data
                if output_width != width:
                    gain_data = _resize_gain(gain_data, (output_width, output_width))
                geometry["hdr"] = {
                    "gain": _data_url(encode_png(gain_data)),
                    "metadata": moonlib.gain_map_metadata(gains),
                    "width": output_width,
                    "height": output_width,
                    "stops": stops,
                }
        image = _component_image(render, component)
        if transparent or output_width != width:
            from PIL import Image

            image = _disk_pil_image(image, should_cancel)
            if transparent:
                image.putalpha(Image.fromarray(render.disk_alpha))
            if output_width != width:
                image = image.resize((output_width, output_width), Image.Resampling.LANCZOS)
        _check_disk_cancelled(should_cancel)
        return image, geometry

    # -- close-up -------------------------------------------------------
    def region(
        self, request: Dict[str, Any],
        cancel: Optional[Callable[[], bool]] = None,
    ) -> Tuple[np.ndarray, Dict[str, Any], str, np.ndarray]:
        """Ray-march the selected area, cache its linear radiance, then process it.

        Returns ``(image, info, render_id, raw)``, where *raw* is the same frame
        with no post-processing at all.  The expensive part is the march;
        everything a slider touches happens in :meth:`process`, against the
        cached array.
        """
        when = request.get("when") or {}
        selection = request.get("selection") or {}
        if not selection:
            raise moonlib.MoonlibError(
                "No selection: drag a box on the Moon image first."
            )
        site = parse_observer(when)
        viewpoint = parse_viewpoint(request)
        earth = _earthshine(request.get("earthshine"))
        # The albedo describes the Earth, not the switch: a frame drawn with
        # earthshine off still reports the truth about the sky it was taken in.
        view = self.view(
            when.get("at") or None, site, earth["earth_geometric_albedo"],
            viewpoint,
        )
        view = _manual_light_view(view, request)
        train = parse_train(request)
        output = request.get("output") or {}

        width = int(_f(output, "width", 1200))
        height = int(_f(output, "height", width))
        for label, value in (("宽", width), ("高", height)):
            if not MIN_PX <= value <= MAX_OUTPUT_PX:
                raise moonlib.MoonlibError(
                    f"输出{label}必须在 64–{MAX_OUTPUT_PX} px 之间（收到 {value}）。"
                )
        settings = MoonRenderSettings(
            width=width,
            height=height,
            samples_per_pixel=int(_f(output, "samples", 2)),
            shadow_steps=int(_f(output, "shadow_steps", REGION_SHADOW_STEPS)),
            band_workers=_parallel(request.get("parallel")),
            photometric_model=_optical_model(
                _light_option(request, "output", "photometric_model")
            ),
            sun_samples=_sun_samples(_light_option(request, "output", "sun_samples")),
            tone="linear",
            keep_components=True,
            sky_ambient=_sky_ambient(_light_option(request, "preview", "sky_ambient")),
            roughness_deg=_roughness(_light_option(request, "output", "roughness_deg")),
            surface_texture=_surface_texture(
                _light_option(request, "output", "surface_texture")
            ),
            terrain_denoise=_terrain_denoise(
                _light_option(request, "output", "terrain_denoise")
            ),
            **_eclipse_photo_options(request, "output"),
            **earth,
        )
        started = time.time()
        lon = _f(selection, "lon", 0.0)
        lat = _f(selection, "lat", 0.0)
        rotation = _f(selection, "rotation_deg", 0.0)
        fov = _f(selection, "fov_radius_arcsec", 200.0)
        base_aspect = _f(selection, "aspect", 1.0)
        ellipse = bool(selection.get("ellipse"))
        corrected = bool(selection.get("corrected"))
        patch = None
        if corrected and ellipse:
            radius_fraction = _opt_f(selection, "radius_fraction")
            if radius_fraction is None:
                radius_fraction = fov / max(1e-9, 0.5 * float(view.angular_diameter_deg) * 3600.0)
            patch = moonlib.selection_ellipse_geometry(
                view, lon, lat, radius_fraction=radius_fraction, aspect=base_aspect,
                rotation_deg=rotation,
            )
            lon, lat = patch.lon_deg, patch.lat_deg
        elif corrected:
            patch = moonlib.selection_correction(
                view, lon, lat, fov_radius_arcsec=fov, aspect=base_aspect,
                rotation_deg=rotation, ground_box=_selection_ground_bounds(selection),
            )
        ground = None
        plate_scale = _opt_f(output, "arcsec_per_pixel")
        if patch is not None:
            ground = _corrected_ground_frame(patch, width, height, ellipse)
            # Trace a source frame that contains the projected boundary. It can
            # have a different aspect from the ground image the user receives.
            scale = min(max(width, height), MAX_OUTPUT_PX)
            aspect = max(1e-6, patch.aspect)
            source_w = max(MIN_PX, math.ceil(scale * min(1.0, 1.0 / aspect)))
            source_h = max(MIN_PX, math.ceil(scale * min(1.0, aspect)))
            # Correct rounding on either source axis and leave room for bilinear sampling.
            actual = source_h / source_w
            fov = math.degrees(math.atan(
                math.tan(math.radians(patch.fov_radius_arcsec / 3600.0))
                * max(1.0, min(1.0, actual) / min(1.0, aspect),
                      min(1.0, 1.0 / actual) / min(1.0, 1.0 / aspect))
                * (1 + 4 / min(source_w, source_h))
            )) * 3600.0
            settings = replace(settings, width=source_w, height=source_h)
            plate_scale = None
        with self._render_slot():
            with self._rendering() as frame_cancel:
                render = moonlib.render_region(
                    view,
                    lon,
                    lat,
                    fov_radius_arcsec=fov,
                    rotation_deg=rotation,
                    arcsec_per_pixel=plate_scale,
                    reference_target=ground is not None,
                    settings=settings,
                    terrain=self.terrain(),
                    cancel=_combined_cancel(frame_cancel, cancel),
                )
        exposure = float(render.stats["exposure_scale"])
        # The total is the sum of the two halves, and the halves are kept as
        # well: 分量出图 exports one of them on its own, and the sum -- which is
        # what every request that does not name a component still gets, bit for
        # bit -- is derived from them here so the two can never drift apart.
        sunlit = np.asarray(render.sunlit, dtype=np.float32) * exposure
        earthshine = (
            np.asarray(render.earthshine, dtype=np.float32) * exposure
            if render.earthshine is not None
            else None
        )
        mask_fraction = None
        orthorectified = ground is not None
        if ground is not None:
            source = region_frame(
                view, lon, lat, render.region.span_km, render.region.width, render.region.height,
                rotation_deg=rotation, target_elevation_km=render.region.target_elevation_km,
            )
            sunlit, earthshine, mask_fraction = _orthorectify_region(
                sunlit, earthshine, source, ground, width, height,
            )
        elif ellipse:
            mask = _ellipse_region_mask(render.region.width, render.region.height)
            mask_fraction = float(np.mean(mask))
            sunlit = _apply_region_mask(sunlit, mask)
            if earthshine is not None:
                earthshine = _apply_region_mask(earthshine, mask)
        linear = sunlit if earthshine is None else sunlit + earthshine
        region_context = render.region.to_dict()
        region_context["render_sun"] = _render_sun(view)
        effective_scale = float(render.stats["arcsec_per_pixel"])
        if ground is not None:
            effective_scale = ground["km_per_pixel"] * 206264.806 / render.region.distance_km
            x0, x1, y0, y1 = ground["bounds_km"]
            region_context.update({
                "width": width, "height": height, "ground_projection": ground,
                "span_km": ground["km_per_pixel"] * min(width, height),
                "ground_sample_km": ground["km_per_pixel"],
                "ground_width_km": x1 - x0, "ground_height_km": y1 - y0,
                "ground_box_km": ground["bounds_km"],
                "corrected_fov_radius_arcsec": patch.fov_radius_arcsec,
                "corrected_aspect": (y1 - y0) / (x1 - x0),
            })
        region_context.update({
            "rotation_deg": rotation,
            "sub_observer_lon_deg": float(view.libration_lon_deg),
            "sub_observer_lat_deg": float(view.libration_lat_deg),
            "observer_distance_km": float(view.distance_km),
            "angular_diameter_deg": float(view.angular_diameter_deg),
            "viewpoint": view.viewpoint.value,
            "corrected": corrected, "ellipse": ellipse, "ellipse_masked": ellipse,
            "orthorectified": orthorectified,
        })
        if mask_fraction is not None:
            region_context["mask_fraction"] = mask_fraction

        # The counter and the frame it names are written together: two requests
        # arriving at once must not be handed the same render_id, or the page
        # would pass the stale-frame check with somebody else's picture.
        with self._lock:
            self._counter += 1
            render_id = str(self._counter)
            self._linear = linear
            self._linear_sunlit = sunlit
            self._linear_earthshine = earthshine
            self._linear_id = render_id
            self._linear_view = view
            self._linear_terrain = getattr(render, "terrain", None)
            self._linear_meta = {
                "arcsec_per_pixel": effective_scale,
                "render_seconds": time.time() - started,
                "exposure_scale": exposure,
                "rotation_deg": float(render.stats.get("rotation_deg") or 0.0),
                "eclipse_hdr_strength": float(render.stats.get("eclipse_hdr_strength", 0.0)),
            }
            self._linear_context = {
                "region": region_context,
                "train": train.to_dict(),
            }
        component = _component(request)
        body = {
            "region": {
                **region_context,
                "render_seconds": time.time() - started,
                "bands": int(render.stats.get("bands", 1)),
                "band_workers": int(render.stats.get("band_workers", 1)),
            },
            "train": train.to_dict(),
            "render_seconds": time.time() - started,
            "earthshine": _earthshine_stats(render.stats),
            "component": component,
        }
        # The page shows two pictures of the same frame: what the geometry
        # produced, and what the processing made of it.  Both come from the one
        # cached array, so producing them together costs one extra tone map --
        # The raw half carries no orientation: a rotation is something done to
        # the photograph, and the geometry pane is the frame the camera saw.
        # Both carry the chosen component: the request picked which radiance
        # this frame is being looked at in.
        raw, raw_info = self.process(
            {"render_id": render_id, "component": component,
             "processing": self.identity_processing(request)},
            render_id=render_id, train=train,
            arcsec_per_pixel=self._linear_meta["arcsec_per_pixel"],
        )
        if request.get("raw_only"):
            # 裸眼3D saves the two simulated frames untouched: no labels, no
            # earthshine and no post-processing controls.  The processed copy
            # would be a second tone map of the same pixels and nothing reads
            # it, so skip it.
            body.setdefault("instrument", raw_info["instrument"])
            body.setdefault("image", raw_info["image"])
            return raw, body, render_id, raw
        image, processing_info = self.process(
            {"render_id": render_id, "component": component, "when": when,
             "telescope": request.get("telescope"),
             "camera": request.get("camera"), "atmosphere": request.get("atmosphere"),
             "processing": request.get("processing")},
            render_id=render_id, train=train,
            arcsec_per_pixel=self._linear_meta["arcsec_per_pixel"],
        )
        body.setdefault("instrument", processing_info["instrument"])
        body.setdefault("image", processing_info["image"])
        return image, body, render_id, raw

    # -- post-processing against the cached render ----------------------
    @staticmethod
    def identity_processing(request: Dict[str, Any]) -> Dict[str, Any]:
        """Processing that changes nothing -- including the orientation.

        The geometry pane is the frame exactly as it was marched.  Rotation and
        mirroring are treatments of the *photograph*: the processed pane gets
        them, the geometry pane keeps the camera's own frame, which is also the
        frame the labels were laid out in.
        """
        return dict(IDENTITY_PROCESSING)

    def _mesh_tile(self, request: Dict[str, Any], *, textured: bool = False):
        """Build the TerrainTile a mesh request describes.

        Kept separate from the JSON and file responses so both export paths
        share exactly the same selection, projection and DEM-window decisions.
        """
        options = request.get("mesh") or {}
        if options.get("source") == "photo":
            if not textured:
                raise moonlib.MoonlibError("实拍纹理支持 GLB 和 Blender 场景。")
            return self._photo_mesh_tile(request, options), options
        when = request.get("when") or {}
        selection = request.get("selection") or {}
        if not selection:
            raise moonlib.MoonlibError("先在月面上选择一块区域。")
        site = parse_observer(when)
        viewpoint = parse_viewpoint(request)
        view = self.view(
            when.get("at") or None, site, viewpoint=viewpoint
        )
        corrected = bool(selection.get("corrected"))
        round_base = bool(selection.get("ellipse"))
        ground_box = _selection_ground_bounds(selection)
        projection = bool(options.get("projection", True))
        # The page sends a valid fallback number in `resolution` as well as
        # `resolution_mode`: an older server that does not know the auto mode
        # then still exports at that number instead of rejecting the 0 sentinel.
        # This server recomputes the exact DEM-matched count from the mode.
        resolution_mode = str(options.get("resolution_mode") or "").strip().lower()
        resolution = (
            0 if resolution_mode == "auto"
            else int(_f(options, "resolution", 0))
        )
        arguments = dict(
            fov_radius_arcsec=_f(selection, "fov_radius_arcsec", 0.0),
            aspect=_f(selection, "aspect", 1.0),
            rotation_deg=_f(selection, "rotation_deg", 0.0),
            radius_fraction=_opt_f(selection, "radius_fraction"),
            long_side_mm=_f(options, "long_side_mm", 100.0),
            base_depth_km=_f(options, "base_depth_km", 2.0),
            vertical_exaggeration=_f(options, "vertical_exaggeration", 1.0),
            resolution=resolution,
            terrain=self.terrain(),
            projection=projection,
            corrected=corrected,
            round_base=round_base,
            ground_box=ground_box,
        )
        if textured:
            photo = _model_photo(request)
            if photo is not None:
                arguments["texture_sampler"] = partial(model_texture, *photo)
        lon = _f(selection, "lon", 0.0)
        lat = _f(selection, "lat", 0.0)
        try:
            tile = moonlib.selection_tile(view, lon, lat, **arguments)
        except moonlib.MoonlibError as exc:
            # A box drawn against the limb can still describe printable ground
            # even when some rays miss the sphere.  The corrected path keeps the
            # valid ground rectangle; retrying that way is better than refusing
            # the export.  A truly far-side target is still rejected.
            if corrected or "past the lunar limb" not in str(exc):
                raise
            arguments["corrected"] = True
            tile = moonlib.selection_tile(view, lon, lat, **arguments)
            options = dict(options)
            options["limb_fallback"] = True
        return tile, options

    def _photo_mesh_tile(self, request: Dict[str, Any], options: Dict[str, Any]):
        """Cut a terrain model from the photo footprint and its calibrated view."""
        step = _opt_f(options, "km_per_sample")
        if step is None or step <= 0.0:
            raise moonlib.MoonlibError("物理分辨率须为正数。")
        photo = _model_photo(request)
        if photo is None:
            raise moonlib.MoonlibError("请导入原照片和 MoonLabeler 校准配置。")
        project, pixels = photo
        geometry = project["geometry"]
        try:
            utc = moonlib.as_utc(str(project.get("utc") or geometry.get("utc") or ""))
        except moonlib.MoonlibError as error:
            raise moonlib.MoonlibError("校准配置缺少有效的拍摄时间。") from error
        points, full_disk = photo_footprint(project)
        sun = np.asarray(geometry["sun"], dtype=float)
        norm = np.linalg.norm(sun)
        if not math.isfinite(norm) or norm <= 0.0:
            raise moonlib.MoonlibError("校准配置的太阳方向无效。")
        sun /= norm
        observer = np.asarray(geometry["observer"], dtype=float)
        observer /= np.linalg.norm(observer)
        distance = float(geometry["distance_km"])
        view = SimpleNamespace(observer_direction=observer, distance_km=distance)
        # Respect the calibrated image's horizontal direction, including roll.
        affine = np.asarray(project["matrix"], dtype=float)[:, :2]
        horizontal = np.linalg.solve(affine, [1.0, 0.0])
        right = horizontal[0] * np.asarray(geometry["right"], dtype=float)
        right -= horizontal[1] * np.asarray(geometry["north"], dtype=float)

        def frame(direction):
            centre = vector_to_spherical(direction)
            lon, lat = centre.lon_deg, centre.lat_deg
            camera = _region_camera(view, lon, lat, None)
            roll = math.degrees(math.atan2(right @ camera["up"], right @ camera["right"]))
            _, _, up, ground_right, ground_up = _selection_ground_frame(camera, lon, lat, roll)
            return lon, lat, camera, roll, up, ground_right, ground_up

        disk_grid = full_disk
        lon, lat, camera, roll, up, ground_right, ground_up = frame(
            observer if disk_grid else points.mean(axis=0))
        reference = PROFILE_RADIUS_KM
        radius_fraction = math.sqrt(1.0 - (reference / distance) ** 2) * (1.0 - 1e-8)
        bounds = None
        if not disk_grid:
            x = reference * np.einsum("ni,i->n", points, ground_right)
            y = reference * np.einsum("ni,i->n", points, ground_up)
            width, height = float(np.ptp(x)), float(np.ptp(y))
            if min(width, height) <= 0.0:
                raise moonlib.MoonlibError("照片没有可测量的月面覆盖范围。")
            # Sample past the estimated footprint to leave space for lens
            # curvature and relief before clipping at the calibrated borders.
            pad = max(width, height) / 32.0
            configured_surface = project.get("projection_surface")
            refinement = (project.get("automatic_recognition") or {}).get("refinement") or {}
            if configured_surface == "terrain" or (
                configured_surface is None and refinement.get("relief_aware") is True
            ):
                # Allow for relief moving the projected position sideways.
                pad += 16.0 * float(np.linalg.norm(np.cross(up, observer)))
            bounds = (float(x.min() - pad), float(x.max() + pad),
                      float(y.min() - pad), float(y.max() + pad))
            width, height = width + 2 * pad, height + 2 * pad
            corner = math.hypot(max(abs(bounds[0]), abs(bounds[1])),
                                max(abs(bounds[2]), abs(bounds[3])))
            disk_grid = corner >= reference or np.any(np.einsum("ni,i->n", points, up) <= 0)
            if disk_grid:
                # The sub-observer tangent disk covers the whole visible
                # hemisphere without clamping the ground grid's corners.
                lon, lat, camera, roll, up, ground_right, ground_up = frame(observer)
                bounds = None
        if disk_grid:
            width = height = 2.0 * reference * radius_fraction
        span = max(width, height)
        intervals = span / step
        capped = intervals > MAX_TILE_RESOLUTION - 1
        samples = MAX_TILE_RESOLUTION if capped else max(3, math.ceil(intervals) + 1)
        fov = math.degrees(math.atan2(min(width, height) / 2.0, camera["distance"])) * 3600.0
        tile = moonlib.selection_tile(
            view, lon, lat, terrain=self.terrain(),
            fov_radius_arcsec=max(0.5, min(3600.0, fov)), rotation_deg=roll,
            corrected=True, ground_box=bounds, round_base=disk_grid,
            radius_fraction=radius_fraction if disk_grid else None,
            resolution=samples, finish_tile=partial(clip_photo_tile, project, pixels),
        )
        info = dict(tile.info,
                    photo_utc=utc.isoformat(), requested_km_per_sample=step,
                    resolution_capped=capped, round_base=full_disk,
                    shape="circle" if full_disk else "photo",
                    diameter_km=tile.info["diameter_km"] if full_disk else None,
                    photo_solar_altitude_deg=math.degrees(math.asin(np.clip(sun @ up, -1.0, 1.0))),
                    photo_solar_azimuth_deg=math.degrees(
                        math.atan2(sun @ ground_right, sun @ ground_up)) % 360.0)
        return replace(tile, info=info)

    def mesh(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Cut the current selection into a printable STL and return it.

        Kept as the JSON/base64 endpoint for API clients and for pages that
        predate the binary file endpoint.  New pages use :meth:`mesh_file`.
        """
        tile, _options = self._mesh_tile(request)
        encoded = base64.b64encode(tile.stl_bytes()).decode("ascii")
        info = tile.as_dict()
        info.update({"format": "stl", "units": "mm"})
        return {
            "info": info,
            "stl": "data:model/stl;base64," + encoded,
        }

    def mesh_file(self, request: Dict[str, Any]):
        """The finished model as binary: STL, or a textured GLB for Blender."""
        model_format = str((request.get("mesh") or {}).get("format") or "stl").strip().lower()
        if model_format in ("glb", "gltf", "gltf-binary", "model/gltf-binary"):
            tile, _ = self._mesh_tile(request, textured=True)
            data = tile.glb_bytes()
            info = tile.as_dict()
            info.update({"format": "glb", "units": "m"})
            return data, info, "model/gltf-binary"
        if model_format not in ("stl", "model/stl"):
            raise moonlib.MoonlibError(
                "mesh.format must be 'stl' or 'glb' "
                f"(got {model_format!r})."
            )
        tile, _ = self._mesh_tile(request)
        data = tile.stl_bytes()
        info = tile.as_dict()
        info.update({"format": "stl", "units": "mm"})
        return data, info, "model/stl"

    def blender_preview(self, request: Dict[str, Any]):
        """Build the same GLB, import it with Blender, and return a .blend.

        The .blend is self-contained: the mesh is imported (not linked), the
        albedo texture is packed, and the scene carries a studio rig plus the
        infinite-sun lunar views.  This is why the page needs a local Blender
        for this one button; STL and GLB export do not.
        """
        with self._blender_lock:
            blender = _find_blender()
            if blender is None:
                raise moonlib.MoonlibError(
                    "未找到 Blender。安装 Blender，或用 MOONLIB_BLENDER "
                    "环境变量指定可执行文件。"
                )
            tile, options = self._mesh_tile(request, textured=True)
            info = tile.as_dict()
            blend_light = str(options.get("blend_light") or "phase").strip().lower()
            if blend_light not in ("low", "phase"):
                blend_light = "phase"
            default_scene = "Lunar Terminator" if blend_light == "low" else "Lunar Sun"
            when = request.get("when") or {}
            at = when.get("at") or None
            lon = float(info.get("lon_deg") or 0.0)
            lat = float(info.get("lat_deg") or 0.0)
            has_solar = False
            solar_alt = 25.0
            solar_az = 250.0
            solar_illuminated = False
            solar_when = str(at or "当前")
            if info.get("photo_utc"):
                has_solar = True
                solar_alt = info["photo_solar_altitude_deg"]
                solar_az = info["photo_solar_azimuth_deg"]
                solar_illuminated = solar_alt > 0.0
                solar_when = info["photo_utc"]
            else:
                try:
                    row = moonlib.lunar_surface_solar(lon, lat, at)
                    has_solar = True
                    solar_alt = float(row.altitude_deg)
                    solar_az = float(row.azimuth_deg)
                    solar_illuminated = bool(row.illuminated)
                    solar_when = row.when_utc.isoformat()
                except Exception:
                    # Keep the studio view when ephemeris is unavailable.
                    has_solar = False
            solar_line = (
                f"高度 {solar_alt:.2f}°，方位 {solar_az:.2f}°"
                if has_solar else "未计算（使用默认方向）"
            )
            long_mm = float(info.get("long_side_mm") or 0.0)
            short_mm = float(info.get("short_side_mm") or 0.0)
            note = (
                f"模型：{long_mm:.1f} × {short_mm:.1f} mm\n"
                f"位置：{lat:.2f}°，{lon:.2f}°\n"
                f"时刻：{solar_when}\n"
                f"太阳：{solar_line}\n"
                f"纹理：{'已打包' if info.get('has_texture') else '无'}\n"
                f"数据源：{info.get('terrain_source') or '未知'}\n"
                f"默认场景：{default_scene}\n"
                "场景：Studio / Lunar Sun / Lunar Terminator\n"
            )
            with tempfile.TemporaryDirectory(prefix="moonlib-blender-") as directory:
                root = Path(directory)
                glb_path = root / "model.glb"
                blend_path = root / "preview.blend"
                script_path = root / "build_preview.py"
                glb_path.write_bytes(tile.glb_bytes())
                script_path.write_text(
                    _blender_preview_script(
                        glb_path, blend_path, note,
                        solar_alt, solar_az, has_solar, default_scene,
                    ),
                    encoding="utf-8",
                )
                _run_blender(blender, script_path, blend_path)
                data = blend_path.read_bytes()
            info.update({
                "format": "blend",
                "units": "m",
                "blender": True,
                "blend_light": blend_light,
                "default_scene": default_scene,
                "scenes": ["Studio", "Lunar Sun", "Lunar Terminator"],
                "solar_altitude_deg": solar_alt,
                "solar_azimuth_deg": solar_az,
                "solar_illuminated": solar_illuminated,
                "solar_has_ephemeris": has_solar,
                "solar_when_utc": solar_when,
            })
            return data, info, "application/x-blender"

    def _whole_moon_texture(self, terrain: Any, width: int) -> Optional[np.ndarray]:
        """The albedo mosaic as an equirectangular RGB texture, north at row 0."""
        if getattr(terrain, "albedo", None) is None:
            return None
        width = max(512, min(2048, int(width)))
        height = max(256, width // 2)
        lon = -180.0 + (np.arange(width) + 0.5) / width * 360.0
        lat = 90.0 - (np.arange(height) + 0.5) / height * 180.0
        lon_grid, lat_grid = np.meshgrid(lon, lat)
        colors = terrain.albedo_rgb(lon_grid, lat_grid, 0)
        if colors is None:
            return None
        return np.asarray(colors[..., :3], dtype=np.float32)

    def _moon_globe(self, size_mm: float = 200.0, resolution: int = 1024):
        """Build (and cache) the whole-Moon textured GLB.

        ``resolution`` is the number of mesh samples around the equator; the
        texture width is twice that (capped at 2048).  The globe is a display
        model: its radius is ``size_mm / 2000`` metres.
        """
        size_mm = max(5.0, min(2000.0, float(size_mm)))
        resolution = max(256, min(2048, int(resolution)))
        with self._globe_lock:
            terrain = self.terrain()
            key = (id(terrain), round(size_mm, 3), resolution)
            if self._globe_cache and self._globe_cache[0] == key:
                data, info = self._globe_cache[1], self._globe_cache[2]
                return data, dict(info)
            try:
                width = int(terrain.dem.grid_shape(2)[1])
            except Exception:
                width = 11520
            step = max(1, int(round(width / float(resolution))))
            mesh = terrain.build_mesh(level=2, step=step, with_albedo=False)
            texture = self._whole_moon_texture(terrain, resolution * 2)
            radius_m = size_mm / 2000.0
            data = mesh.glb_bytes(texture, radius_m=radius_m, name="Moon")
            sources = getattr(terrain, "sources", None)
            source = ""
            if sources is not None and getattr(sources, "dem_path", None):
                source = os.path.basename(str(sources.dem_path))
            info = {
                "format": "glb",
                "units": "m",
                "scope": "moon",
                "diameter_m": size_mm / 1000.0,
                "diameter_mm": size_mm,
                "diameter_km": 3474.8,
                "radius_m": radius_m,
                "resolution": resolution,
                "n_vertices": int(mesh.n_vertices),
                "n_faces": int(mesh.n_faces),
                "has_texture": texture is not None,
                "texture_size": (
                    [int(texture.shape[1]), int(texture.shape[0])]
                    if texture is not None else [2, 2]
                ),
                "glb_bytes": len(data),
                "terrain_source": source,
            }
            self._globe_cache = (key, data, info)
            return data, dict(info)

    def whole_moon_glb(self, request: Dict[str, Any]):
        moon = request.get("moon") or {}
        data, info = self._moon_globe(
            _f(moon, "size_mm", 200.0),
            int(_f(moon, "resolution", 1024.0)),
        )
        return data, info, "model/gltf-binary"

    def whole_moon_blender(self, request: Dict[str, Any]):
        """A textured globe .blend with the current-phase scene."""
        with self._blender_lock:
            blender = _find_blender()
            if blender is None:
                raise moonlib.MoonlibError(
                    "未找到 Blender。安装 Blender，或用 MOONLIB_BLENDER "
                    "环境变量指定可执行文件。"
                )
            moon_options = request.get("moon") or {}
            size_mm = _f(moon_options, "size_mm", 200.0)
            resolution = int(_f(moon_options, "resolution", 1024.0))
            data, base_info = self._moon_globe(size_mm, resolution)
            when = request.get("when") or {}
            at = when.get("at") or None
            site = parse_observer(when)
            viewpoint = parse_viewpoint(request)
            view = self.view(at, site, viewpoint=viewpoint)
            sub_observer_lon = float(view.sub_observer_lon_deg)
            sub_observer_lat = float(view.sub_observer_lat_deg)
            solar_ok = False
            subsolar_lon = 0.0
            subsolar_lat = 0.0
            try:
                solar = moonlib.lunar_surface_solar(0.0, 0.0, at)
                subsolar_lon = float(solar.subsolar_lon_deg)
                subsolar_lat = float(solar.subsolar_lat_deg)
                solar_ok = True
            except Exception:
                solar_ok = False
            note = (
                f"全月面：直径 {size_mm:.1f} mm（显示比例，实际 3,474.8 km）\n"
                f"分辨率：{resolution}（赤道采样数）\n"
                f"太阳下点：{subsolar_lon:.2f}°，{subsolar_lat:.2f}°\n"
                f"相机下点：{sub_observer_lon:.2f}°，{sub_observer_lat:.2f}°\n"
                "场景：Current phase\n"
                f"纹理：{'已打包' if base_info.get('has_texture') else '无'}\n"
            )
            with tempfile.TemporaryDirectory(prefix="moonlib-globe-") as directory:
                root = Path(directory)
                glb_path = root / "moon.glb"
                blend_path = root / "moon.blend"
                script_path = root / "build_globe_preview.py"
                glb_path.write_bytes(data)
                script_path.write_text(
                    _blender_globe_script(
                        glb_path, blend_path, note,
                        sub_observer_lon, sub_observer_lat,
                        subsolar_lon, subsolar_lat,
                    ),
                    encoding="utf-8",
                )
                _run_blender(blender, script_path, blend_path)
                blend = blend_path.read_bytes()
            info = dict(base_info)
            info.update({
                "format": "blend",
                "units": "m",
                "scope": "moon",
                "blender": True,
                "scenes": ["Current phase"],
                "subsolar_lon_deg": subsolar_lon,
                "subsolar_lat_deg": subsolar_lat,
                "sub_observer_lon_deg": sub_observer_lon,
                "sub_observer_lat_deg": sub_observer_lat,
                "solar_has_ephemeris": solar_ok,
            })
            return blend, info, "application/x-blender"

    def psf_defaults(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """The PSF panel's 自动 numbers, without needing a rendered frame.

        The same arithmetic :func:`process` uses (:func:`moonlib.diffraction_ring_defaults`),
        fed the current train and either the frame's own sampling or the
        instrument's plate scale.  The page calls it only when it has no report
        from a render yet, so the first click on an empty 自动 field can show the
        number that would be used.
        """
        train = parse_train(request)
        scale = _f(request, "arcsec_per_pixel", train.plate_scale_arcsec)
        if scale <= 0.0:
            scale = train.plate_scale_arcsec
        return moonlib.diffraction_ring_defaults(
            train.telescope, arcsec_per_pixel=scale,
        )

    def process(
        self,
        request: Dict[str, Any],
        *,
        render_id: Optional[str] = None,
        train: Any = None,
        arcsec_per_pixel: Optional[float] = None,
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """Apply blur, sharpening and the level controls to the cached frame.

        Everything here is an operation on an array that already exists, so it
        costs milliseconds and can run on every slider move.  A request may name
        one *component* instead of the whole picture; that is the same frame and
        the same treatment, metered on the chosen half's own range (see
        :func:`_component_exposure`), so it is still a slider-speed operation.
        """
        with self._lock:
            if self._linear is None:
                raise moonlib.MoonlibError(
                    "No rendered frame to process yet; press 生成模拟 first."
                )
            requested = render_id or request.get("render_id")
            if requested and self._linear_id and str(requested) != self._linear_id:
                raise StaleRender(
                    f"That frame is no longer the cached one (have "
                    f"{self._linear_id}, asked for {requested}); render again."
                )
            component = _component(request)
            linear = self._linear
            # The cached arrays are already exposed for the scene, which is what
            # the sunlit surface is metered on; a component is exposed for
            # *itself* on top of that.  ``image`` is the case the page has always
            # posted, and it goes through this call with the arithmetic it
            # always did -- one multiply by exactly 1.0.
            component_exposure = 1.0
            if component != "image":
                linear = (self._linear_sunlit if component == "sunlit"
                          else self._linear_earthshine)
                if linear is None:  # pragma: no cover - both are kept together
                    raise moonlib.MoonlibError(
                        f"这一帧没有保留 {component} 分量，请重新生成模拟。"
                    )
                component_exposure = _component_exposure(linear)
            linear_id = self._linear_id
            meta = dict(self._linear_meta)
            context = dict(self._linear_context)
        if train is None:
            train = parse_train(request)
        if arcsec_per_pixel is None:
            arcsec_per_pixel = float(meta.get("arcsec_per_pixel") or 1.0)

        processing = request.get("processing") or {}
        atmosphere = request.get("atmosphere") or {}
        started = time.time()
        rotation = _f(processing, "rotation_deg", 0.0)
        mirror = str(processing.get("mirror") or "none")
        photons = _opt_f(processing, "noise_photons")
        sigma = _f(processing, "noise_sigma", 0.0)
        sharpen = _sharpen_radius(processing, arcsec_per_pixel)
        image = moonlib.process_photograph(
            linear,
            None,
            train,
            exposure_scale=component_exposure,
            eclipse_hdr_strength=(0.0 if component == "earthshine"
                                  else float(meta.get("eclipse_hdr_strength", 0.0))),
            arcsec_per_pixel=arcsec_per_pixel,
            seeing_fwhm_arcsec=_f(atmosphere, "seeing", 0.8),
            frame_selection_gain=_f(atmosphere, "frame_selection_gain", 1.0),
            blur_strength=_f(processing, "blur_strength", 1.0),
            diffraction=_f(processing, "diffraction", 0.0),
            sharpen_strength=_f(processing, "sharpen_strength", 1.0),
            saturation=_f(processing, "saturation", 1.0),
            gain=_f(processing, "gain", 1.0),
            offset=_f(processing, "offset", 0.0),
            gamma=_f(processing, "gamma", 1.0),
            rotation_deg=rotation,
            mirror=mirror,
            **sharpen,
            **(_processing_extras(processing)),
            noise_photons=photons,
            noise_sigma=sigma,
            noise_seed=noise_seed(linear_id, photons, sigma),
        )
        # The report has to describe the frame that was just made, so it is
        # handed the same radius the mask was built with rather than the
        # multiple it would otherwise re-derive.
        report = moonlib.instrument_report(
            train.telescope,
            arcsec_per_pixel=arcsec_per_pixel,
            seeing_fwhm_arcsec=_f(atmosphere, "seeing", 0.8),
            frame_selection_gain=_f(atmosphere, "frame_selection_gain", 1.0),
            sharpen_radius_factor=sharpen["sharpen_radius_factor"],
            mask_radius_arcsec=sharpen["sharpen_radius_arcsec"],
        )
        info = {
            # The region is a property of the *frame* (from the cache); the train
            # is a property of this call, and reporting the cached one made the
            # readout disagree with the pixels as soon as the telescope changed.
            "region": context.get("region"),
            "train": train.to_dict(),
            "component": component,
            "instrument": report,
            "image": {
                "shape": [int(image.shape[0]), int(image.shape[1])],
                "min": float(image.min()),
                "max": float(image.max()),
                "mean": float(image.mean()),
            },
            "process_seconds": time.time() - started,
            "render_id": linear_id,
        }
        return image, info

    def default_settings(self) -> Dict[str, Any]:
        """The root ``default.conf``, as settings only.

        A missing or malformed file is not fatal: the page has markup defaults
        and must still open.  The error travels beside the empty settings so
        the caller can say what happened without breaking startup.
        """
        path = DEFAULT_CONF
        if not path.is_file():
            return {"path": str(path), "settings": {}, "saved_utc": None}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            return {"path": str(path), "settings": {}, "saved_utc": None,
                    "error": f"default.conf 读不出来：{error}"}
        settings = payload.get("settings") if isinstance(payload, dict) else None
        if not isinstance(settings, dict):
            return {"path": str(path), "settings": {}, "saved_utc": None,
                    "error": "default.conf 不是本页的设置文件。"}
        return {
            "path": str(path),
            "settings": settings,
            "saved_utc": payload.get("saved_utc"),
        }

    def save_default_settings(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Overwrite the root ``default.conf`` with the page's current values."""
        settings = request.get("settings") if isinstance(request, dict) else None
        if not isinstance(settings, dict):
            raise SettingsError("默认设置内容必须是一个 JSON 对象。")
        payload = {
            "schema": "moonlib-web-settings/1",
            "saved_utc": _utc_iso(time.time()),
            "settings": settings,
        }
        try:
            body = json.dumps(payload, ensure_ascii=False, indent=2,
                              allow_nan=False)
        except (TypeError, ValueError) as error:
            raise SettingsError(f"默认设置无法序列化：{error}") from error
        if len(body.encode("utf-8")) > SETTINGS_MAX_BYTES:
            raise SettingsError("默认设置过大（上限 256 KB）。")
        temporary = DEFAULT_CONF.with_suffix(".conf.part")
        try:
            temporary.write_text(body + "\n", encoding="utf-8")
            temporary.replace(DEFAULT_CONF)
        except OSError as error:
            raise SettingsError(f"写不进 default.conf：{error}") from error
        finally:
            temporary.unlink(missing_ok=True)
        return {
            "path": str(DEFAULT_CONF),
            "bytes": DEFAULT_CONF.stat().st_size,
            "saved_utc": payload["saved_utc"],
        }

    def _clair_specs(self):
        with self._clair_lock:
            if self._clair_specs_cache is None:
                self._clair_specs_cache = load_clair_obscur(
                    self._clair_user_path, builtin_path=self._clair_builtin_path)
            return self._clair_specs_cache

    def _clair_revision(self) -> str:
        try:
            data = self._clair_user_path.read_bytes()
        except FileNotFoundError:
            data = b""
        return hashlib.sha256(data).hexdigest()

    def clair_editor(self) -> Dict[str, Any]:
        with self._clair_lock:
            before = self._clair_revision()
            rows = clair_rows(self._clair_builtin_path, self._clair_user_path, strict=True)
            if before != self._clair_revision():
                raise moonlib.MoonlibError("事件文件刚刚被修改，请刷新后重试。")
            return {"columns": CLAIR_COLUMNS, "rows": rows, "revision": before}

    def _save_clair_rows(self, rows: Any) -> None:
        if not isinstance(rows, list):
            raise moonlib.MoonlibError("事件表格格式无效。")
        originals = {
            spec_key(values["事件"]): {column: values[column] for column in CLAIR_COLUMNS}
            for values in read_clair_rows(self._clair_builtin_path, strict=True)
            if values["事件"].strip()
        }
        native_titles = set(originals)
        titles = set()
        seen_originals = set()
        saved = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("values"), dict):
                raise moonlib.MoonlibError("事件表格格式无效。")
            original = str(row.get("original") or "")
            values = {}
            for column in CLAIR_COLUMNS:
                value = row["values"].get(column)
                values[column] = "" if value is None else str(value)
            if original:
                if original not in originals or original in seen_originals:
                    raise moonlib.MoonlibError("原生事件标识无效，请刷新后重试。")
                seen_originals.add(original)
            elif not any(value.strip() for value in values.values()):
                continue
            title = values["事件"].strip()
            if title:
                key = spec_key(title)
                if key in titles or (key in native_titles and key != original):
                    raise moonlib.MoonlibError(f"事件名称重复：{title}。")
                titles.add(key)
            if not original or values != originals[original]:
                saved.append({**values, ORIGINAL_COLUMN: original or "custom"})

        path = self._clair_user_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                writer = csv.DictWriter(handle, fieldnames=(*CLAIR_COLUMNS, ORIGINAL_COLUMN))
                writer.writeheader()
                writer.writerows(saved)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def update_clair_editor(self, request: Dict[str, Any]) -> Dict[str, Any]:
        action = request.get("action")
        with self._clair_lock:
            if action != "refresh":
                current = self.clair_editor()
                if request.get("revision") != current["revision"]:
                    raise moonlib.MoonlibError("事件文件已更新，请刷新后重试。")
                if action == "save":
                    rows = request.get("rows")
                elif action == "restore":
                    rows = [row for row in current["rows"] if not row["original"]]
                elif action == "clear_custom":
                    rows = [row for row in current["rows"] if row["original"]]
                else:
                    raise moonlib.MoonlibError("未知的编辑操作。")
                self._save_clair_rows(rows)
            self._clair_specs_cache = None
            return {**self.clair_editor(), "catalogue": self.clair_obscur_catalogue()}

    def clair_obscur_catalogue(self) -> Dict[str, Any]:
        """The editable event list, sorted by its reference colongitude."""
        specs = self._clair_specs()
        return {
            "count": len(specs),
            "user_file": str(self._clair_user_path),
            "user_file_exists": self._clair_user_path.is_file(),
            "events": [
                {
                    "key": spec.key,
                    "kind": f"clair:{spec.key}",
                    "title": spec.title,
                    "label": display_label(spec),
                    "colongitude_deg": spec.sort_colongitude,
                    "anchored": spec.anchored,
                    "anchor": {"lon": spec.lon, "lat": spec.lat} if spec.anchored else None,
                    "colongitude_only": spec.colongitude_only,
                    "incomplete": spec.incomplete,
                    "direction": spec.direction,
                    "source": spec.source,
                }
                for spec in specs
            ],
        }

    def refresh_clair_obscur(self) -> Dict[str, Any]:
        with self._clair_lock:
            self._clair_specs_cache = None
            return self.clair_obscur_catalogue()

    def events(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Forecast the events of one kind inside one time range.

        One kind per request: the page shows them one at a time (the switch is
        single-choice), and the highest-moon searches are the expensive part.
        """
        when = request.get("when") or {}
        kind = str(request.get("kind") or "full_moon")
        if kind == "today":
            return self.today_events(request)
        site = parse_observer(when)
        start = str(request.get("start") or "")
        end = str(request.get("end") or "")
        if not start or not end:
            raise moonlib.MoonlibError("事件预报需要开始与结束时间。")
        # The two old highest-moon names are accepted as aliases: a saved CSV
        # or a settings file from 1.4.1 should still work after the merge.
        known = set(moonlib.EVENT_KINDS) | {"highest_full", "highest_quarter"}
        if kind.startswith("clair:"):
            key = kind.split(":", 1)[1]
            specs = self._clair_specs()
            if not any(spec.key == key for spec in specs):
                raise moonlib.MoonlibError(f"未知的 Clair-Obscur 事件 {key!r}。")
            found = clair_obscur_events(
                site, moonlib.as_time_range((start, end)),
                specs=specs, keys={key},
            )
        elif kind in known:
            found = moonlib.moon_events(site, start, end, kinds=[kind])
        else:
            raise moonlib.MoonlibError(
                f"未知的事件类型 {kind!r}；可选：{', '.join(moonlib.EVENT_KINDS)}。"
            )
        return {
            "kind": kind,
            "start": start,
            "end": end,
            "observer": {"lat": site.lat, "lon": site.lon},
            "events": [event.to_dict() for event in found],
        }

    def today_events(self, request: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Visible recommendations for the selected local civil day."""
        offset = max(-23.0, min(23.0, _finite(_tz_offset(request), 8.0)))
        zone = timezone(timedelta(hours=offset))
        selected = (request.get("when") or {}).get("at")
        instant = moonlib.as_utc(selected) if selected else (now or datetime.now(timezone.utc))
        local = instant.astimezone(zone)
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        site = parse_observer(request.get("when") or {}).with_timezone(zone)
        prior, later = start - timedelta(hours=12), end + timedelta(hours=12)
        kinds = (
            "new_moon", "first_quarter", "full_moon", "last_quarter", "supermoon",
            "lunar_eclipse", "planet_conjunction", "planet_occultation", "cheshire_moon",
        )
        events = moonlib.moon_events(site, prior, later, kinds=kinds)
        if any(event.kind in kinds[:4] for event in events):
            year_start = start.replace(month=1, day=1)
            year_end = year_start.replace(year=year_start.year + 1)
            events.extend(moonlib.moon_events(site, year_start, year_end, kinds=["annual_extremes"]))
        specs = self._clair_specs()
        widest = max(((spec.colong_end - spec.colong_start) % 360
                      for spec in specs if spec.colongitude_only), default=0.0)
        # Anchored scans allow windows of up to two days. A colongitude-only
        # window can be longer. Allow for a slow advance of 10° per day.
        padding = timedelta(days=max(2, widest / 10 + 1))
        clair_window = moonlib.as_time_range((start - padding, end + padding))
        events.extend(clair_obscur_events(site, clair_window, specs=specs))
        for item in self.crescents({
            "when": request.get("when") or {}, "start": start.isoformat(),
            "end": end.isoformat(), "limit": 50,
        }, observer=site)["items"]:
            events.append(MoonEvent(
                kind="crescent", title="极低照明度", when_utc=moonlib.as_utc(item["best_utc"]),
                altitude_deg=item["moon_elevation_deg"], detail=item["night"],
                observable=item["moon_elevation_deg"] > 0.0,
                window_start_utc=moonlib.as_utc(item["window_start_utc"]),
                window_end_utc=moonlib.as_utc(item["window_end_utc"]),
                metrics={**item["metrics"], "daylight": item["sun_elevation_deg"] > 0,
                         "sun_altitude_deg": item["sun_elevation_deg"]},
            ))

        rows = []
        for event in sorted(events, key=lambda row: row.when_utc):
            if event.kind == "new_moon" or (event.kind == "annual_extremes" and "朔月" in event.title):
                continue
            if event.observable and start <= event.when_utc < end:
                rows.append(event.to_dict())
                continue
            # Effects and occultations can remain observable after their best
            # instant, including when their window crosses local midnight.
            if not (event.kind.startswith("clair:") or event.kind == "planet_occultation"):
                continue
            if event.window_start_utc is None or event.window_end_utc is None:
                continue
            lo = max(start, event.window_start_utc)
            hi = min(end, event.window_end_utc)
            if hi <= lo:
                continue
            planet = event.metrics.get("planet")
            samples = [lo + (hi - lo) * index / 24 for index in range(24)]
            visible = []
            for at in samples:
                et = moonlib.to_et(at)
                altitude = moonlib.az_el("MOON", et, site).elevation_deg
                if altitude > 0 and (planet not in DAYLIGHT_INVISIBLE_PLANETS
                                    or moonlib.az_el("SUN", et, site).elevation_deg <= 0):
                    visible.append((altitude, at))
            if visible:
                altitude, at = max(visible)
                et = moonlib.to_et(at)
                metrics = {**event.metrics, **event_metrics(site, et)}
                sun = moonlib.az_el("SUN", et, site).elevation_deg
                metrics.update(sun_altitude_deg=sun, daylight=sun > 0)
                rows.append(replace(event, when_utc=at, altitude_deg=altitude,
                                    observable=True, metrics=metrics).to_dict())
        rows.sort(key=lambda row: row["when_utc"])
        return {"kind": "today", "date": start.date().isoformat(),
                "start": start.isoformat(), "end": end.isoformat(), "events": rows}

    def birthday_moon(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Similar Moon phases around one instant, within a libration error.

        The page supplies the same kind of instant the calculator does: local
        time, latitude/longitude and a tolerance for the two libration angles.
        Candidates are sampled once per lunation in a +/-50 year window, so a
        search is hundreds -- not 18 000 -- ephemeris calls.  Results are in
        chronological order, because the page's 下一个/上一个 walk time.
        """
        when = request.get("when") or {}
        site = parse_observer(when)
        local_at = str(when.get("at") or "")
        if not local_at:
            raise moonlib.MoonlibError("生日月亮需要日期时间。")
        tz_hours = _tz_offset(request)
        reference = moonlib.view_geometry(site, local_at)
        try:
            error = max(0.0, min(10.0, _f(request, "error", 0.5)))
        except Exception:
            error = 0.5
        synodic = 29.530588853
        candidates = []
        for k in range(-618, 619):
            if k == 0:
                continue
            candidate_time = reference.when_utc + timedelta(days=k * synodic)
            try:
                view = moonlib.view_geometry(site, candidate_time)
            except Exception:
                continue
            if (abs(view.libration_lon_deg - reference.libration_lon_deg) > error
                    or abs(view.libration_lat_deg - reference.libration_lat_deg) > error):
                continue
            score = (
                abs(view.illuminated_fraction - reference.illuminated_fraction) * 60.0
                + abs(view.phase_angle_deg - reference.phase_angle_deg) * 0.08
                + abs(view.angular_diameter_deg - reference.angular_diameter_deg) * 8.0
            )
            candidates.append((view.when_utc, score, view))
        candidates.sort(key=lambda item: item[0])
        results = []
        for when_utc, score, view in candidates:
            local = when_utc.astimezone(
                timezone(timedelta(hours=tz_hours)))
            results.append({
                "date": local.date().isoformat(),
                "local_time": local.strftime("%Y-%m-%dT%H:%M"),
                "when_utc": when_utc.isoformat(),
                "score": round(float(score), 3),
                "illumination_percent": round(view.illuminated_percent, 2),
                "phase_angle_deg": round(view.phase_angle_deg, 2),
                "libration_lon_deg": round(view.libration_lon_deg, 2),
                "libration_lat_deg": round(view.libration_lat_deg, 2),
                "diameter_arcmin": round(view.angular_diameter_deg * 60.0, 2),
            })
        local_ref = reference.when_utc.astimezone(
            timezone(timedelta(hours=tz_hours)))
        return {
            "when_utc": reference.when_utc.isoformat(),
            "local_time": local_ref.strftime("%Y-%m-%dT%H:%M"),
            "libration_error_deg": error,
            "reference": {
                "local_time": local_ref.strftime("%Y-%m-%dT%H:%M"),
                "illumination_percent": round(reference.illuminated_percent, 2),
                "phase_angle_deg": round(reference.phase_angle_deg, 2),
                "libration_lon_deg": round(reference.libration_lon_deg, 2),
                "libration_lat_deg": round(reference.libration_lat_deg, 2),
                "diameter_arcmin": round(reference.angular_diameter_deg * 60.0, 2),
            },
            "results": results,
        }

    def crescents(self, request: Dict[str, Any], *,
                  observer: Optional[moonlib.Observer] = None) -> Dict[str, Any]:
        """"极低照明度": the thinnest crescent sessions of a period.

        The library already knows when a crescent is observable; this reports
        the *extreme* ones -- within two nights of the new moon, thinnest
        first -- with everything a reader needs to plan the shot: which night,
        how much of the disc is lit, the elongation and the Moon's altitude at
        the best moment, and the range of the session it belongs to.
        """
        when = request.get("when") or {}
        site = observer or parse_observer(when)
        start = str(request.get("start") or "")
        end = str(request.get("end") or "")
        if not start or not end:
            raise moonlib.MoonlibError("极低照明度需要开始与结束时间。")
        limit = int(_f(request, "limit", 50))
        if not 1 <= limit <= 50:
            raise moonlib.MoonlibError(f"最多显示 50 条（收到 {limit}）。")
        nights = str(request.get("nights") or "both")
        rows = moonlib.extreme_crescents(
            site, (start, end), nights=nights, days_around_new_moon=1, limit=limit
        )
        items = [
            {
                "local_date": row["local_date"],
                "night": row["night"],
                "session": row["session"],
                "best_utc": row["best_utc"],
                "best_local": row["best_local"],
                "window_start_utc": row["window_start_utc"],
                "window_end_utc": row["window_end_utc"],
                "illumination_percent": round(float(row["illumination_percent"]), 3),
                "elongation_deg": round(float(row["elongation_deg"]), 2),
                "moon_elevation_deg": round(float(row["moon_elevation_deg"]), 2),
                "sun_elevation_deg": round(float(row["sun_elevation_deg"]), 2),
                "age_days": round(float(row["age_days"]), 3),
                "nights_from_new_moon": int(row["nights_from_new_moon"]),
                "photo_score": round(float(row["photo_score"]), 3),
                "yallop": (row.get("visibility") or {}).get("yallop", {}).get("verdict"),
                # The table's later columns are measured at the best moment,
                # exactly like an event row; the geometry above is already
                # that moment, so this only fills in the missing quantities.
                "metrics": event_metrics(site, row["best_utc"]),
            }
            for row in rows
        ]
        return {
            "start": start,
            "end": end,
            "observer": {"lat": site.lat, "lon": site.lon},
            "nights": nights,
            "limit": limit,
            "items": items,
        }

    # -- 区域补片 ---------------------------------------------------------
    def patch_download(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Fetch a high-resolution patch covering the current selection.

        This is the answer to "the global product is 59 m at best, and I am
        looking at one crater": a few hundred megabytes of the finer product,
        clipped to the frame the reader is actually looking at, instead of tens
        of gigabytes of the whole Moon.  The download runs in the background --
        a two-degree patch of SLDEM2015 is a minute of HTTP ranges -- and the
        page polls :meth:`patch_status`.
        """
        from moonlib import online

        product = str(request.get("product") or "")
        if product not in {item["id"] for item in online.catalogue()}:
            raise moonlib.MoonlibError(
                f"未知的在线数据源：{product!r}；可选 "
                f"{', '.join(item['id'] for item in online.catalogue())}"
            )
        selection = request.get("selection") or {}
        lon = _f(selection, "lon", 0.0)
        lat = _f(selection, "lat", 51.0)
        fov = _f(selection, "fov_radius_arcsec", 30.0)
        if not (0.5 <= fov <= 3600.0):
            raise moonlib.MoonlibError(
                f"选框视场半径要在 0.5–3600″ 之间（收到 {fov}）。"
            )
        output = request.get("output") or {}
        width = int(_f(output, "width", 600))
        height = int(_f(output, "height", width))
        when = request.get("when") or {}
        site = parse_observer(when)
        view = self.view(
            when.get("at") or None, site, viewpoint=parse_viewpoint(request)
        )

        footprint = moonlib.selection_footprint(
            view, lon, lat, fov_radius_arcsec=fov, width=width, height=height,
            rotation_deg=_f(selection, "rotation_deg", 0.0),
            terrain=self.terrain(),
        )
        if footprint is None:  # pragma: no cover - the frame misses the disk
            raise moonlib.MoonlibError("选框没有落在这张月面上。")
        bounds = online.patch_bounds_for(
            footprint["lon_min"], footprint["lon_max"],
            footprint["lat_min"], footprint["lat_max"],
            margin_deg=moonlib.moonview.WINDOW_MARGIN_DEG,
        )
        product_info = online.CATALOGUE[product]
        ppd = product_info["pixels_per_degree"]
        itemsize = int(np.dtype(product_info["dtype"]).itemsize)
        megabytes = (ppd ** 2 * (bounds[1] - bounds[0]) * (bounds[3] - bounds[2])
                     * itemsize / 1e6)
        lon_tag = f"{'e' if lon >= 0 else 'w'}{abs(lon):.2f}".replace(".", "p")
        lat_tag = f"{'n' if lat >= 0 else 's'}{abs(lat):.2f}".replace(".", "p")
        name = f"{product}_{lon_tag}_{lat_tag}"
        destination = moonlib.terrain.resolve_cache_dir() / "regions" / (name + ".npy")

        with self._patch_lock:
            self._patch_seq += 1
            job_id = str(self._patch_seq)
            self._patches[job_id] = {
                "id": job_id,
                "state": "running",
                "product": product,
                "label": product_info["label"],
                "name": name,
                "km_per_px": float(product_info["metres_per_px"]) / 1000.0,
                "progress": 0.0,
                "message": "准备中",
                "bounds": [round(v, 4) for v in bounds],
                "bytes": None,
                "error": None,
            }
            job = self._patches[job_id]
            cancel = threading.Event()
            self._patch_cancels[job_id] = cancel
        thread = threading.Thread(
            target=self._run_patch,
            args=(job, product, bounds, destination, name, cancel),
            daemon=True,
        )
        thread.start()
        return {"id": job_id, "product": product, "name": name,
                "label": product_info["label"],
                "km_per_px": float(product_info["metres_per_px"]) / 1000.0,
                "bounds": job["bounds"], "megabytes": round(megabytes, 1)}

    def _run_patch(self, job: Dict[str, Any], product: str, bounds: tuple,
                   destination: Path, name: str,
                   cancel: threading.Event) -> None:
        from moonlib import online

        def progress(fraction: float, message: str) -> None:
            with self._patch_lock:
                if cancel.is_set():
                    return
                job["progress"] = float(fraction)
                job["message"] = message

        temporary = destination.with_name(destination.name + ".part")
        try:
            sidecar = online.fetch_patch(
                product, bounds[0], bounds[1], bounds[2], bounds[3],
                destination, progress=progress, name=name,
                should_stop=cancel.is_set,
            )
            with self._patch_lock:
                job.update(state="done", progress=1.0,
                           message=f"{sidecar['shape'][1]}×{sidecar['shape'][0]} px",
                           bytes=int(destination.stat().st_size),
                           path=str(destination), bounds=sidecar["bounds"])
        except online.PatchCancelled:
            temporary.unlink(missing_ok=True)
            with self._patch_lock:
                job.update(state="cancelled", progress=0.0,
                           message="已终止，未完成的中间文件已清理",
                           error=None, bytes=None)
        except Exception as error:  # pragma: no cover - surfaced to the page
            temporary.unlink(missing_ok=True)
            with self._patch_lock:
                job.update(state="failed", error=str(error),
                           message=f"下载失败：{error}")

    def patch_cancel(self, job_id: str) -> Dict[str, Any]:
        """Ask a running regional download to stop and clean its temporary file.

        Cooperative: the worker checks the flag between range reads and before
        it replaces the finished ``.npy``.  A previous complete patch for the
        same rectangle is left alone -- cancelling a replacement must not erase
        the data that was already good.
        """
        with self._patch_lock:
            job = self._patches.get(job_id)
            if job is None:
                raise moonlib.MoonlibError(f"没有这个下载任务：{job_id}")
            if job["state"] not in ("running", "queued", "cancelling"):
                return dict(job)
            event = self._patch_cancels.get(job_id)
            if event is None:
                raise moonlib.MoonlibError("这个下载任务已经结束。")
            event.set()
            job["state"] = "cancelling"
            job["message"] = "正在终止…"
            return dict(job)

    def patch_status(self, job_id: str) -> Dict[str, Any]:
        with self._patch_lock:
            job = self._patches.get(job_id)
            if job is None:
                raise moonlib.MoonlibError(f"没有这个下载任务：{job_id}")
            return dict(job)

    # -- animation --------------------------------------------------------
    def animation(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Start an MP4 animation in the background and hand back its id.

        A sequence of renders is minutes of work, so the request only *starts*
        it; the page then polls :meth:`animation_status` and fetches the file
        when it is done.  The job holds the render slot for its whole life, so
        it is one ray march at a time like everything else -- and one cancel
        flag, so 终止 stops the frame being traced as well as the ones after it.
        """
        when = request.get("when") or {}
        site = parse_observer(when)
        viewpoint = parse_viewpoint(request)
        start = str(request.get("start") or "")
        end = str(request.get("end") or "")
        if not start or not end:
            raise moonlib.MoonlibError("动画需要开始与结束时间。")
        step = _f(request, "step_seconds", 60.0)
        if not step > 0.0:
            raise moonlib.MoonlibError("时间步长必须大于 0 秒。")
        span = moonlib.to_et(end) - moonlib.to_et(start)
        if span < 0.0:
            raise moonlib.MoonlibError("动画的结束时间早于开始时间。")
        total = int(math.floor(span / step + 1e-9)) + 1
        if total > ANIMATION_MAX_FRAMES:
            raise moonlib.MoonlibError(
                f"这一动画有 {total} 帧，超过上限 {ANIMATION_MAX_FRAMES} 帧；"
                "把时间步长调大，或把起止范围缩短。"
            )

        output = request.get("output") or {}
        width = int(_f(output, "width", 1000))
        height = int(_f(output, "height", width))
        for side, value in (("宽", width), ("高", height)):
            if not MIN_PX <= value <= MAX_DISK_PX:
                raise moonlib.MoonlibError(
                    f"动画分辨率{side}必须在 {MIN_PX}–{MAX_DISK_PX} px 之间"
                    f"（收到 {value}）。"
                )
        earth = _earthshine(request.get("earthshine"))
        # Read before the settings: which kind of frame this is decides the
        # shadow step budget (see below).
        region = request.get("region")
        if region is not None and not isinstance(region, dict):
            raise moonlib.MoonlibError("region must be an object when it is given.")
        settings = MoonRenderSettings(
            width=width,
            height=height,
            samples_per_pixel=int(_f(output, "samples", 1)),
            shadow_steps=_animation_shadow_steps(output, region),
            band_workers=_parallel(request.get("parallel")),
            photometric_model=_optical_model(
                _light_option(request, "output", "photometric_model")
            ),
            sun_samples=_sun_samples(_light_option(request, "output", "sun_samples")),
            tone="srgb",
            keep_components=True,
            sky_ambient=_sky_ambient(_light_option(request, "preview", "sky_ambient")),
            roughness_deg=_roughness(_light_option(request, "output", "roughness_deg")),
            surface_texture=_surface_texture(
                _light_option(request, "output", "surface_texture")
            ),
            terrain_denoise=_terrain_denoise(
                _light_option(request, "output", "terrain_denoise")
            ),
            **_eclipse_photo_options(request, "output"),
            **earth,
        )
        # The file's size is a separate question from the render's: frames can
        # be rendered at the scale the physics resolves and written at the size
        # the reader asked for.  One number for a square frame, a pair for one
        # whose shape is the selection's own; nothing is resampled when absent.
        scale_to = _animation_size(request.get("scale_to"))
        if scale_to is not None:
            sides = scale_to if isinstance(scale_to, list) else [scale_to]
            if not all(MIN_PX <= side <= MAX_DISK_PX for side in sides):
                raise moonlib.MoonlibError(
                    "动画输出分辨率必须在 "
                    f"{MIN_PX}–{MAX_DISK_PX} px 之间（收到 {scale_to}）。"
                )
        smooth_px = _f(request, "smooth_px", 0.0)
        if smooth_px < 0.0:
            raise moonlib.MoonlibError("动画的平滑半径不能是负数。")
        timestamp = _animation_timestamp(request.get("timestamp"))
        origin = request.get("observer_origin", "topocentric")
        if origin not in ("topocentric", "geocentric"):
            raise moonlib.MoonlibError("动画视点须为站心或地心。")
        geometry_options = {
            "geocentric": origin == "geocentric",
            "apparent_size": bool(request.get("apparent_size")),
        }
        frames_request = request.get("save_frames")
        saved_frames = None
        if frames_request is not None:
            if not isinstance(frames_request, dict):
                raise moonlib.MoonlibError("原始单帧的设置格式无效。")
            saved_frames = {
                "timestamp": _animation_timestamp(frames_request.get("timestamp")),
                "annotations": _animation_annotations(frames_request.get("annotations")),
            }
        hdr = request.get("hdr") or {}
        fps = _f(request, "fps", 12.0)
        if not fps > 0.0:
            raise moonlib.MoonlibError("帧率必须大于 0。")
        apply_processing = bool(request.get("apply_processing"))
        if apply_processing and bool(hdr.get("on")):
            raise moonlib.MoonlibError(
                "「应用后期处理」与 HDR 不能同时开：后期处理链的终点是显示图，"
                "没有线性帧可以写成 HDR。"
            )
        annotations = _animation_annotations(request.get("annotations"))
        if annotations.get("on") and bool(hdr.get("on")):
            raise moonlib.MoonlibError(
                "「地貌」与 HDR 不能同时开：标注是 sRGB 的图形，不是线性光，"
                "写不进 HDR 视频。"
            )
        processing = dict(request.get("processing") or {})
        atmosphere = dict(request.get("atmosphere") or {})
        train = parse_train(request) if apply_processing else None

        # 单帧预览: the same request, one frame out of it instead of a job.  It
        # is answered here rather than by a second endpoint so the preview and
        # the file go through one parse -- a preview that accepted parameters
        # the run would reject (or the other way round) is worse than none.
        if bool(request.get("preview")):
            return self._animation_preview(
                site, start, end, step, settings, region, train, atmosphere,
                processing, smooth_px, timestamp, annotations, scale_to,
                viewpoint, **geometry_options,
            )

        # The cancel flag is made *here*, before the thread exists: 终止 pressed
        # the instant after 开始动画 has to reach this job, and a flag created
        # inside the worker would leave that press pointing at the frame before
        # it.  The render slot is taken here too, so "one ray march at a time"
        # is decided by whoever asks, not by the order two threads wake up in.
        self._take_render_slot()
        cancel = threading.Event()
        finish = threading.Event()
        try:
            with self._animation_lock:
                self._cancel_event = cancel
                self._animation_cancel = cancel
                self._animation_seq += 1
                job_id = str(self._animation_seq)
                self._animations[job_id] = {
                    "id": job_id,
                    "state": "running",
                    "frames": 0,
                    "total": int(total),
                    "progress": 0.0,
                    "message": "准备中",
                    "path": None,
                    "error": None,
                    "seconds": 0.0,
                    "fps": float(fps),
                    "hdr": bool(hdr.get("on")),
                    "finish": finish,
                    "partial": False,
                }
                self._purge_animations()
            thread = threading.Thread(
                target=self._run_animation,
                args=(job_id, site, start, end, step, settings, fps,
                      bool(hdr.get("on")), float(_f(hdr, "stops", 3.0)),
                      region, cancel, finish, scale_to, train, atmosphere,
                      processing, smooth_px, timestamp, annotations, viewpoint),
                kwargs={**geometry_options, "saved_frames": saved_frames},
                daemon=True,
            )
            thread.start()
        except Exception:
            with self._animation_lock:
                if self._animation_cancel is cancel:
                    self._animation_cancel = None
            self._render_lock.release()
            raise
        return {"id": job_id, "state": "running", "total": int(total)}

    def _animation_preview(
        self, site: Any, start: str, end: str, step: float, settings: Any,
        region: Optional[Dict[str, Any]], train: Any, atmosphere: Dict[str, Any],
        processing: Dict[str, Any], smooth_px: float,
        timestamp: Optional[Dict[str, Any]], annotations: Dict[str, Any],
        scale_to: Optional[Any], viewpoint: str = "earth",
        *, geocentric: bool = False, apparent_size: bool = False,
    ) -> Dict[str, Any]:
        """The run's first frame, finished exactly the way the file's would be.

        The whole range is handed to the generator and only the first frame is
        taken, because that is what makes the preview the *video's* first frame:
        with 当前选框 the run cuts one window covering every frame, so a preview
        that asked for "just this instant" could sample a different window than
        the file will.

        HDR is not previewed as HDR -- a PNG cannot carry PQ -- so the reader
        sees the SDR tone map the still viewer would show.
        """
        started = time.time()
        frames = moonlib.animation_frames(
            site, start, end, step, settings=settings, region=region,
            terrain=self.terrain(), graceful=True, viewpoint=viewpoint,
            geocentric=geocentric, apparent_size=apparent_size,
        )
        with self._render_slot():
            frame = next(iter(frames))
        processor = (
            _frame_processor(train, atmosphere or {}, processing or {}, "preview")
            if train is not None else None
        )
        painter = (
            _AnimationLabelPainter(self, annotations or {}, settings, region,
                                   processing if train is not None else None)
            if annotations and annotations.get("on") else None
        )
        pixels = processor(frame) if processor is not None else None
        image = pixels if pixels is not None else frame.render.image
        from moonlib.anim import finish_frame

        finished = finish_frame(
            _frame_carrier(frame, image),
            scale_to=scale_to, smooth_px=smooth_px, timestamp=timestamp,
            annotate=painter,
        )
        array = np.asarray(finished)
        if array.dtype == np.uint8:
            array = array.astype(np.float32) / 255.0
        return {
            "preview": {
                "image": _data_url(encode_png(array)),
                "width": int(array.shape[1]),
                "height": int(array.shape[0]),
                "when_utc": str(frame.when_utc),
                "seconds": time.time() - started,
            }
        }

    def _animation_dir(self) -> Path:
        directory = moonlib.cache_dir() / "animations"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _purge_animations(self) -> None:
        """Keep the last few jobs, and delete the files of the ones dropped.

        Called with the lock held, from the request that starts a new job: the
        only moment at which the table is allowed to grow.
        """
        finished = [
            job for job in self._animations.values()
            if job["state"] in ("done", "failed", "cancelled")
        ]
        finished.sort(key=lambda job: int(job["id"]))
        dropped = finished[:-ANIMATION_KEEP] if len(finished) > ANIMATION_KEEP else []
        for job in dropped:
            path = job.get("path")
            if job.get("archive"):
                shutil.rmtree(Path(job["archive"]).parent, ignore_errors=True)
            elif path:
                try:
                    Path(path).unlink()
                except OSError:  # pragma: no cover - already gone
                    pass
            self._animations.pop(job["id"], None)

    def _run_animation(self, job_id: str, site: Any, start: str, end: str,
                       step: float, settings: Any, fps: float, hdr: bool,
                       hdr_stops: float, region: Optional[Dict[str, Any]],
                       cancel: threading.Event, finish: threading.Event,
                       scale_to: Optional[Any] = None,
                       train: Any = None, atmosphere: Optional[Dict[str, Any]] = None,
                       processing: Optional[Dict[str, Any]] = None,
                       smooth_px: float = 0.0,
                       timestamp: Optional[Dict[str, Any]] = None,
                       annotations: Optional[Dict[str, Any]] = None,
                       viewpoint: str = "earth", *, geocentric: bool = False,
                       apparent_size: bool = False,
                       saved_frames: Optional[Dict[str, Any]] = None) -> None:
        """Render every frame and encode them, off the request thread.

        Owns the render slot and the cancel flag that :meth:`animation` took
        before it started this thread, and gives both back when it is done.
        """
        directory = None
        path = None
        archive = None
        try:
            output_dir = self._animation_dir()
            if saved_frames is not None:
                directory = Path(tempfile.mkdtemp(prefix=f"moon-{job_id}-", dir=output_dir))
                output_dir = directory
            path = output_dir / f"moon-animation-{job_id}.mp4"
            frames = moonlib.animation_frames(
                site, start, end, step, settings=settings, region=region,
                terrain=self.terrain(),
                # 立即保存 and 终止 share the same generator, but only the hard
                # flag may interrupt a frame: a partial file full of half-traced
                # frames is worse than waiting one frame for the encoder.
                cancel=lambda: bool(cancel.is_set() or finish.is_set()),
                graceful=True,
                render_cancel=cancel.is_set,
                viewpoint=viewpoint, geocentric=geocentric, apparent_size=apparent_size,
            )

            processor = (
                _frame_processor(train, atmosphere or {}, processing or {}, job_id)
                if train is not None else None
            )
            painter = (
                _AnimationLabelPainter(self, annotations or {}, settings, region,
                                       processing if train is not None else None)
                if annotations and annotations.get("on") else None
            )

            from moonlib.anim import finish_frame

            frame_painter = None
            if saved_frames is not None and saved_frames["annotations"]["on"]:
                frame_painter = _AnimationLabelPainter(
                    self, saved_frames["annotations"], settings, region, None,
                )

            def counted():
                for index, frame in enumerate(frames, start=1):
                    if directory is not None:
                        pixels = finish_frame(frame, annotate=frame_painter,
                                              timestamp=saved_frames["timestamp"])
                        image = np.asarray(pixels)
                        if image.dtype == np.uint8:
                            image = image.astype(np.float32) / 255.0
                        (directory / f"frame-{index:05d}.png").write_bytes(encode_png(image))
                    with self._animation_lock:
                        job = self._animations.get(job_id)
                        if job is not None:
                            job["frames"] += 1
                            job["message"] = frame.when_utc
                            job["progress"] = job["frames"] / max(1, job["total"])
                    pixels = processor(frame) if processor is not None else None
                    if pixels is None and painter is None:
                        # Untouched frame: hand the encoder the real thing, so
                        # HDR keeps its linear components and everything else
                        # keeps the instant.
                        yield frame
                        continue
                    # Anything that replaced or drew into the pixels still has to
                    # carry the frame's camera and instant: 后期处理 replaces the
                    # image, the painter needs the view, and a timestamp needs
                    # `when_utc` -- yielding a bare array here is what made
                    # 「含时间戳」 fail whenever it was the only per-frame option
                    # on.  The carrier is the shape `anim._display_frame` reads.
                    image = pixels if pixels is not None else frame.render.image
                    yield _frame_carrier(frame, image)

            info = moonlib.write_animation(path, counted(), fps=fps, hdr=hdr,
                                           stops=hdr_stops, scale_to=scale_to,
                                           smooth_px=smooth_px, timestamp=timestamp,
                                           annotate=painter)
            if directory is not None and not cancel.is_set():
                archive = directory / f"moon-animation-{job_id}.zip"
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.write(path, path.name)
                    for still in sorted(directory.glob("frame-*.png")):
                        if cancel.is_set():
                            break
                        bundle.write(still, still.name)
            if cancel.is_set():
                # 终止 arrived while the encoder was finishing: the file it just
                # wrote is not what the reader asked for.
                try:
                    path.unlink()
                except OSError:  # pragma: no cover - already gone
                    pass
                with self._animation_lock:
                    job = self._animations.get(job_id)
                    if job is not None:
                        job.update(state="cancelled", message="已终止")
                return
            with self._animation_lock:
                job = self._animations.get(job_id)
                if job is not None:
                    partial = (bool(finish.is_set())
                               and int(job.get("frames", 0)) < int(job.get("total", 0)))
                    job.update(
                        state="done", progress=1.0,
                        message="已保存已生成的帧" if partial else "完成",
                        partial=partial,
                        path=str(path), archive=str(archive) if archive else None,
                        seconds=float(info.get("seconds", 0.0)),
                        bytes=int(path.stat().st_size) if path.is_file() else 0,
                    )
        except moonlib.MoonlibError as error:
            cancelled = "cancel" in str(error).lower()
            try:
                if path is not None:
                    path.unlink()
            except OSError:  # pragma: no cover - nothing was written
                pass
            with self._animation_lock:
                job = self._animations.get(job_id)
                if job is not None:
                    job.update(
                        state="cancelled" if cancelled else "failed",
                        message=str(error), error=None if cancelled else str(error),
                    )
        except Exception as error:  # pragma: no cover - surfaced to the page
            traceback.print_exc()
            with self._animation_lock:
                job = self._animations.get(job_id)
                if job is not None:
                    job.update(state="failed", message=str(error), error=str(error))
        finally:
            with self._animation_lock:
                job = self._animations.get(job_id)
                keep_output = job is not None and job["state"] == "done"
                if self._animation_cancel is cancel:
                    self._animation_cancel = None
            if directory is not None and not keep_output:
                shutil.rmtree(directory, ignore_errors=True)
            self._render_lock.release()

    def animation_status(self, job_id: str) -> Dict[str, Any]:
        with self._animation_lock:
            job = self._animations.get(job_id)
            if job is None:
                raise moonlib.MoonlibError(f"没有这个动画任务：{job_id}")
            payload = dict(job)
        payload["url"] = f"/api/animation/{job_id}/file" if payload["state"] == "done" else None
        payload.pop("path", None)
        archive = payload.pop("archive", None)
        payload["frames_url"] = (f"/api/animation/{job_id}/frames"
                                 if payload["state"] == "done" and archive else None)
        # A threading.Event is not JSON, and the page has no use for it.
        payload.pop("finish", None)
        return payload

    def finish_animation(self, job_id: str) -> Dict[str, Any]:
        """Stop after the frame being traced and encode what is already there.

        This is 立即保存, not 终止: the cancel flag interrupts a frame and the
        file is deleted, while this flag is read between frames and the encoder
        keeps everything it was given.  It is safe to press before the first
        frame lands -- the generator always lets at least one frame through.
        """
        with self._animation_lock:
            job = self._animations.get(job_id)
            if job is None:
                raise moonlib.MoonlibError(f"没有这个动画任务：{job_id}")
            if job["state"] != "running":
                raise moonlib.MoonlibError(
                    f"动画 {job_id} 已经结束（{job['state']}），不能立即保存。"
                )
            event = job.get("finish")
            if event is None:  # pragma: no cover - older jobs before this field
                raise moonlib.MoonlibError("这个动画任务不支持立即保存。")
            event.set()
            job["message"] = "正在保存已生成的帧"
        return {"id": job_id, "state": "running", "saving": True}

    def animation_file(self, job_id: str, *, archive: bool = False) -> Path:
        key = "archive" if archive else "path"
        with self._animation_lock:
            job = self._animations.get(job_id)
            if job is None or job["state"] != "done" or not job.get(key):
                raise moonlib.MoonlibError(f"动画 {job_id} 的文件尚未准备好。")
            path = Path(job[key])
        if not path.is_file():  # pragma: no cover - purged under our feet
            raise moonlib.MoonlibError(f"动画 {job_id} 的文件已经不在了。")
        return path

    # -- HDR gain-map JPEG ------------------------------------------------
    def hdr_jpeg(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Wrap a finished SDR picture in a gain-map JPEG (ISO 21496-1).

        The page composes the base -- its landform names, the eyepiece, the
        centring -- and the render supplied the gain map.  This is the
        *packaging* step, and it belongs on this side because a gain map is a
        second JPEG spliced inside the first, with an MPF index and an XMP
        block, and no canvas can write one.
        """
        base = _decode_data_url(request.get("base"), "RGB", "the HDR base image")
        gains = _decode_data_url(request.get("gain"), "L", "the HDR gain map")
        metadata = request.get("metadata") or {}
        shift = request.get("shift") or [0, 0]
        sdr = np.asarray(base, dtype=np.float32) / 255.0
        data = np.asarray(gains, dtype=np.float32) / 255.0
        data = _shift_gain(data, int(shift[0]), int(shift[1]))
        if data.shape[:2] != sdr.shape[:2]:
            data = _resize_gain(data, sdr.shape[:2])
        gain = _gain_map_from_metadata(data, metadata)
        quality = int(_f(request, "quality", 95))
        with tempfile.TemporaryDirectory(prefix="moonlib-hdr-") as directory:
            path = Path(directory) / "hdr.jpg"
            info = moonlib.write_gain_map_jpeg(
                path, sdr, gain, quality=quality, metadata=metadata
            )
            body = path.read_bytes()
        encoded = base64.b64encode(body).decode("ascii")
        return {"image": "data:image/jpeg;base64," + encoded, "hdr": info}

    # -- settings files --------------------------------------------------
    def settings_save(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Write one page of parameters under a user-chosen name."""
        from datetime import datetime, timezone

        payload = {
            "schema": "moonlib-web-settings/1",
            "saved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "settings": request.get("settings"),
        }
        written = self.settings.write(request.get("name"), payload)
        return {"saved": written, "files": self.settings.list()["files"]}

    # -- names on the frame the page is looking at ----------------------
    def annotations(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Project the named-landform catalogue into one frame.

        There is no recognition anywhere in this path: the frame's own camera
        says where each name belongs, which is the whole advantage of labelling
        a simulation rather than a photograph.
        """
        frame_name = str(request.get("frame") or "disk")
        language = str(request.get("language") or DEFAULT_LANGUAGE)
        if language not in moonlib.LANGUAGES:
            raise moonlib.MoonlibError(
                f"language must be one of {', '.join(moonlib.LANGUAGES)}; "
                f"got {language!r}."
            )
        classes = request.get("classes")
        if classes is not None:
            if not isinstance(classes, (list, tuple)):
                raise moonlib.MoonlibError("classes must be a list of class keys.")
            classes = [str(key) for key in classes]
        satellite = str(request.get("satellite") or "full")
        if satellite not in ("full", "letter"):
            satellite = "full"
        related = request.get("related")
        related = str(related).strip() if related not in (None, "") else None
        # A region caption is set across the formation it names (a mare's name
        # on the mare) instead of beside it with a leader; obstacles are the
        # rectangles the page has already drawn -- the movable scale bar -- that
        # no name may be set on top of.
        region = bool(request.get("region", False))
        obstacles = _obstacle_rects(request.get("obstacles"))
        focus = request.get("focus")
        if isinstance(focus, dict):
            focus = {
                "lon_deg": _f(focus, "lon", 0.0),
                "lat_deg": _f(focus, "lat", 0.0),
                "radius_deg": max(0.0, _f(focus, "radius_deg", 0.0)),
                "aspect": max(0.05, _f(focus, "aspect", 1.0)),
                "rotation_deg": _f(focus, "rotation_deg", 0.0),
            }
            if not focus["radius_deg"] > 0.0:
                focus = None
        else:
            focus = None
        diameters = request.get("terminator_diameters")
        if diameters is not None:
            try:
                low, high = map(float, diameters)
            except (TypeError, ValueError) as error:
                raise moonlib.MoonlibError("阴影带地貌需要最小及最大直径。") from error
            if not 0 <= low <= high < math.inf:
                raise moonlib.MoonlibError("阴影带地貌直径范围无效。")
            diameters = (low, high)
        options = {
            "max_labels": max(0, int(_f(request, "labels", DEFAULT_LABELS))),
            "min_radius_px": max(0.0, _f(request, "min_radius_px", DEFAULT_MIN_RADIUS_PX)),
            "font_px": max(6.0, _f(request, "font_px", DEFAULT_LABEL_FONT_PX)),
            "crater_emphasis": max(
                0.0, min(8.0, _f(request, "crater_emphasis", 1.5))
            ),
            "only_illuminated": bool(request.get("only_illuminated", True)),
            "language": language,
            "classes": classes,
            "outline_min_radius_px": max(
                0.0, _f(request, "outline_min_radius_px", DEFAULT_OUTLINE_RADIUS_PX)
            ),
            "satellite": satellite,
            "satellites": bool(request.get("satellites", True)),
            "crater_suffix": bool(request.get("crater_suffix", False)),
            "avoid_overlap": bool(request.get("avoid_overlap", True)),
            "focus": focus,
            "related": related or None,
            "lunar100": bool(request.get("lunar100", False)),
            "terminator_diameters": diameters,
            "region": region,
            "obstacles": obstacles,
        }
        if frame_name == "disk":
            when = request.get("when") or {}
            view = self.view(
                when.get("at") or None,
                parse_observer(when),
                viewpoint=parse_viewpoint(request),
            )
            view = _manual_light_view(view, request)
            preview = request.get("preview") or {}
            width = int(_f(preview, "width", PREVIEW_WIDTH))
            frame = moonlib.disk_frame(view, width, width)
        elif frame_name == "region":
            frame = self.cached_region_frame(request.get("render_id"))
        else:
            raise moonlib.MoonlibError(
                f"unknown frame {frame_name!r}; expected 'disk' or 'region'."
            )
        started = time.time()
        # Names go where the picture has them, not where the reference sphere
        # under it would: the renderer draws the height field, so a label placed
        # on the sphere drifts off its own feature by the relief there -- a
        # kilometre of it is 0.65 px on a 2400 px frame.  A close-up may have
        # been traced against a finer regional window than the global pyramid,
        # so it must annotate against that same window.
        terrain = self.terrain()
        if frame_name == "region":
            with self._lock:
                terrain = self._linear_terrain or terrain
        options["terrain"] = terrain
        # The planner only needs the classes it may draw.  Filtering the 10 581
        # feature catalogue here, where the class is already known, keeps a
        # single-family refresh from projecting the other 10 000 names.
        catalogue = self.catalogue()
        if classes is not None:
            wanted = set(classes)
            include_lunar100 = bool(options["lunar100"])
            catalogue = tuple(
                feature for feature in catalogue
                if feature_class(feature.kind, feature.diameter_km) in wanted
                or (include_lunar100 and bool(getattr(feature, "lunar100", 0)))
            )
        # A crater near the limb is a circle standing on the height field; its
        # catalogue centre and the middle of the shape the reader sees are not
        # the same pixel.  The page wants the marker in the middle of the
        # crater, so it takes the projected rim's centroid.
        options["center_on_rim"] = True
        payload = moonlib.annotate_frame(frame, catalogue, **options).to_dict()
        payload["seconds"] = time.time() - started
        # Echo the request in the words the wire uses, so the page can quote the
        # density it actually got rather than the one it meant to ask for.
        payload["request"] = {
            "frame": frame_name,
            "labels": options["max_labels"],
            "min_radius_px": options["min_radius_px"],
            "font_px": options["font_px"],
            "only_illuminated": options["only_illuminated"],
            "language": options["language"],
            "classes": options["classes"],
            "outline_min_radius_px": options["outline_min_radius_px"],
            "center_on_rim": True,
            "satellite": options["satellite"],
            "satellites": options["satellites"],
            "avoid_overlap": options["avoid_overlap"],
            "focus": options["focus"],
            "related": options["related"],
            "lunar100": options["lunar100"],
            "region": options["region"],
            "obstacles": len(options["obstacles"]),
        }
        return payload

    def features(self) -> Dict[str, Any]:
        """Keep the search index on the same catalogue revision as the labels."""
        with self._lock:
            catalogue = self._catalogue_locked()
            if self._feature_index is None:
                self._feature_index = feature_index(catalogue)
            return self._feature_index

    # -- 测量工具 ---------------------------------------------------------
    def profile(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Heights under a drawn line, or across a drawn circle's radius.

        The page's 测量工具 draws on the *sky* picture, so every request carries
        ground lon/lat and the sampling happens in the library, on the DEM: a
        line is the great circle between its endpoints, and a circle is the mean
        of each ring between its centre and its rim -- the radial profile a
        reader asks for by drawing a circle, not one arbitrary spoke of it.
        """
        started = time.time()
        kind = str(request.get("kind") or "line").strip().lower()
        if kind not in ("line", "circle"):
            raise moonlib.MoonlibError("测量剖面只支持 line 或 circle。")
        samples = int(round(_f(request, "samples", PROFILE_SAMPLES_DEFAULT)))
        terrain = self.terrain()
        if kind == "line":
            a = _ground_pair(request.get("a"), "a")
            b = _ground_pair(request.get("b"), "b")
            body = moonlib.terrain.ground_profile(
                terrain, line=(a, b), samples=samples)
        else:
            centre = _ground_pair(request.get("center"), "center")
            radius_km = _f(request, "radius_km", 0.0)
            azimuths = int(round(_f(request, "azimuths", PROFILE_AZIMUTHS_DEFAULT)))
            body = moonlib.terrain.ground_profile(
                terrain, circle=(centre, radius_km), samples=samples,
                azimuths=azimuths)
        body["seconds"] = round(time.time() - started, 3)
        return body

    def cached_region_frame(self, render_id: Optional[Any] = None):
        """Camera of the close-up on screen, or an error saying to render first."""
        wanted = "先生成模拟图像，再添加月面地貌。"
        with self._lock:
            if self._linear is None or self._linear_view is None:
                raise moonlib.MoonlibError(wanted)
            requested = render_id or self._linear_id
            if str(requested) != str(self._linear_id):
                raise StaleRender(
                    f"That frame is no longer the cached one (have "
                    f"{self._linear_id}, asked for {requested}); render again."
                )
            region = dict(self._linear_context.get("region") or {})
            rotation = float(self._linear_meta.get("rotation_deg") or 0.0)
            view = self._linear_view
        if not region:
            raise moonlib.MoonlibError(wanted)
        with self._lock:
            terrain = self._linear_terrain
        frame = moonlib.region_frame(
            view,
            float(region["lon_deg"]),
            float(region["lat_deg"]),
            float(region["span_km"]),
            int(region["width"]),
            int(region["height"]),
            rotation,
            terrain=terrain or self.terrain(),
            target_elevation_km=region.get("target_elevation_km"),
        )

        ground = region.get("ground_projection")
        return GroundFrameProjection(**vars(frame), ground=ground) if ground else frame


# ---------------------------------------------------------------------------
# 测量工具: the ground under a line, and the ground around a circle
# ---------------------------------------------------------------------------
def _ground_pair(value: Any, label: str) -> Tuple[float, float]:
    """One selenographic point from ``{"lon": ..., "lat": ...}``."""
    if not isinstance(value, dict):
        raise moonlib.MoonlibError(f"{label} must be an object with lon and lat.")
    lon = _opt_f(value, "lon")
    lat = _opt_f(value, "lat")
    if lon is None or lat is None:
        raise moonlib.MoonlibError(f"{label} needs both lon and lat, in degrees.")
    if not (-90.0 <= lat <= 90.0):
        raise moonlib.MoonlibError(f"{label}.lat must lie in -90 to 90 degrees.")
    return float(lon), float(lat)


class StaleRender(moonlib.MoonlibError):
    """The client asked to process a frame the server no longer holds."""


# ---------------------------------------------------------------------------
# settings files
# ---------------------------------------------------------------------------
class SettingsError(moonlib.MoonlibError):
    """A settings file cannot be read or written as asked."""


def settings_name(raw: Any) -> str:
    """Turn a user-typed name into a safe file stem.

    Everything that is not alphanumeric, CJK punctuation or a space is dropped,
    and the directory part of any path is thrown away, so a name can never walk
    out of the settings directory.  Returns an empty string when nothing usable
    is left, and callers turn that into an error.
    """
    text = Path(str(raw or "")).name.strip()
    if text.lower().endswith(SETTINGS_SUFFIX):
        text = text[: -len(SETTINGS_SUFFIX)]
    allowed = " ._-()[]（）【】"
    kept = "".join(ch for ch in text if ch.isalnum() or ch in allowed).strip(" .")
    return kept[:SETTINGS_NAME_MAX]


class SettingsStore:
    """The directory of ``.conf`` files behind the settings panel."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def path_for(self, name: Any) -> Path:
        stem = settings_name(name)
        if not stem:
            raise SettingsError("请给设置文件起个名字（只允许字母、数字、中文与空格）。")
        return self.directory / (stem + SETTINGS_SUFFIX)

    def list(self) -> Dict[str, Any]:
        files = []
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*" + SETTINGS_SUFFIX)):
                try:
                    stat = path.stat()
                except OSError:  # pragma: no cover - raced deletion
                    continue
                files.append(
                    {
                        "name": path.stem,
                        "bytes": int(stat.st_size),
                        "saved_utc": _utc_iso(stat.st_mtime),
                    }
                )
        return {"dir": str(self.directory), "files": files}

    def read(self, name: Any) -> Dict[str, Any]:
        path = self.path_for(name)
        if not path.is_file():
            raise SettingsError(f"没有这个设置文件：{path.stem}")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise SettingsError(f"{path.stem} 读不出来：{error}") from error
        if not isinstance(payload, dict) or not isinstance(payload.get("settings"), dict):
            raise SettingsError(f"{path.stem} 不是本页导出的设置文件。")
        payload["name"] = path.stem
        return payload

    def write(self, name: Any, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise SettingsError("设置内容必须是一个 JSON 对象。")
        path = self.path_for(name)
        body = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
        if len(body.encode("utf-8")) > SETTINGS_MAX_BYTES:
            raise SettingsError("设置文件过大（上限 256 KB）。")
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".part")
        try:
            temporary.write_text(body + "\n", encoding="utf-8")
            temporary.replace(path)
        except OSError as error:
            raise SettingsError(f"写不进 {path.stem}：{error}") from error
        finally:
            temporary.unlink(missing_ok=True)
        return {"name": path.stem, "bytes": path.stat().st_size,
                "saved_utc": _utc_iso(path.stat().st_mtime)}


def _utc_iso(timestamp: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def _animation_shadow_steps(output: Dict[str, Any], region: Any) -> int:
    """The shadow budget for an animation frame.

    The same policy a still of the same kind uses, in one place: a close-up gets
    what 1.3.4 settled on for close-ups, the whole disk gets the disk budget.
    The animation used to hard-code 48, which is the *old* quality -- its frames
    kept the stair-stepped shadow edges the stills had already lost.
    """
    return int(_f(output, "shadow_steps",
                  REGION_SHADOW_STEPS if region is not None else DISK_SHADOW_STEPS))


def _frame_carrier(frame: Any, image: Any) -> Any:
    """Wrap post-processed pixels back into a frame-shaped object.

    The encoder reads the instant, the camera and the pixels off the item; a
    bare array has only the third, which is why 含时间戳 used to fail the moment
    后期处理 replaced the image.  One constructor for both the run and the
    preview, so the two cannot drift.
    """
    render = SimpleNamespace(image=image)
    view = getattr(getattr(frame, "render", None), "view", None)
    region = getattr(getattr(frame, "render", None), "region", None)
    render.view = view
    render.region = region
    render.terrain = getattr(frame.render, "terrain", None)
    render.stats = getattr(frame.render, "stats", None) or {}
    return SimpleNamespace(et=getattr(frame, "et", None),
                           when_utc=getattr(frame, "when_utc", None),
                           render=render)


def _frame_processor(
    train: Any,
    atmosphere: Dict[str, Any],
    processing: Dict[str, Any],
    job_id: str,
):
    """The 后期处理 chain, as a function from an animation frame to pixels.

    The same :func:`moonlib.process_photograph` call :meth:`MoonService.process`
    makes for a single frame, with one difference that matters for a sequence:
    the noise seed includes the frame number.  A frozen seed would stamp the
    *same* grain pattern on every frame, which is not what noise looks like --
    it would read as a dirty lens rather than as a sensor.

    The frames are processed where they were rendered.  Seeing, diffraction and
    sharpening are all angular quantities, so applying them before any
    resampling is the only order that means anything.
    """
    index = itertools.count()

    def apply(frame: Any) -> np.ndarray:
        render = getattr(frame, "render", None)
        if render is None:
            raise moonlib.MoonlibError(
                "「应用后期处理」需要渲染出的帧，而不是已经处理过的像素。"
            )
        sunlit = getattr(render, "sunlit", None)
        earthshine = getattr(render, "earthshine", None)
        if sunlit is None or earthshine is None:
            raise moonlib.MoonlibError(
                "这一帧没有保留 sunlit/earthshine 分量，无法应用后期处理。"
            )
        stats = getattr(render, "stats", None) or {}
        scale = float(stats.get("exposure_scale", 1.0))
        linear = (np.asarray(sunlit, dtype=np.float64)
                  + np.asarray(earthshine, dtype=np.float64)) * scale
        photons = _opt_f(processing, "noise_photons")
        sigma = _f(processing, "noise_sigma", 0.0)
        plate_scale = float(stats.get("arcsec_per_pixel") or 1.0)
        return moonlib.process_photograph(
            linear,
            None,
            train,
            exposure_scale=1.0,
            eclipse_hdr_strength=float(stats.get("eclipse_hdr_strength", 0.0)),
            arcsec_per_pixel=plate_scale,
            seeing_fwhm_arcsec=_f(atmosphere, "seeing", 0.8),
            frame_selection_gain=_f(atmosphere, "frame_selection_gain", 1.0),
            blur_strength=_f(processing, "blur_strength", 1.0),
            diffraction=_f(processing, "diffraction", 0.0),
            sharpen_strength=_f(processing, "sharpen_strength", 1.0),
            **_sharpen_radius(processing, plate_scale),
            **(_processing_extras(processing)),
            saturation=_f(processing, "saturation", 1.0),
            gain=_f(processing, "gain", 1.0),
            offset=_f(processing, "offset", 0.0),
            gamma=_f(processing, "gamma", 1.0),
            rotation_deg=_f(processing, "rotation_deg", 0.0),
            mirror=str(processing.get("mirror") or "none"),
            noise_photons=photons,
            noise_sigma=sigma,
            noise_seed=noise_seed(f"{job_id}#{next(index)}", photons, sigma),
        )

    return apply


def _animation_size(value: Any) -> Optional[Any]:
    """The file's frame size: ``None``, one number, or a ``(width, height)`` pair.

    A whole-disk animation is square and says so with one number; a close-up's
    shape is the selection's own, so it says so with two.  Anything else is a
    caller's mistake and is reported rather than guessed at.
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return [int(value[0]), int(value[1])]
        except (TypeError, ValueError) as exc:
            raise moonlib.MoonlibError(
                f"动画输出分辨率必须是两个整数（收到 {value!r}）。"
            ) from exc
    raise moonlib.MoonlibError(
        f"动画输出分辨率必须是一个数或一对数（收到 {value!r}）。"
    )


#: Where a time stamp may be burned in, as the page names the corners.
_TIMESTAMP_CORNERS = ("left-top", "right-top", "left-bottom", "right-bottom")


def _animation_timestamp(value: Any) -> Optional[Dict[str, Any]]:
    """The 含时间戳 block, or ``None`` when the reader did not ask for one."""
    if not value:
        return None
    if not isinstance(value, dict):
        raise moonlib.MoonlibError("时间戳设置必须是一个对象。")
    corner = str(value.get("corner") or "left-top")
    if corner not in _TIMESTAMP_CORNERS:
        raise moonlib.MoonlibError(
            f"时间戳位置只能是 {'/'.join(_TIMESTAMP_CORNERS)}（收到 {corner!r}）。"
        )
    margin = _f(value, "margin_px", 16.0)
    if margin < 0.0:
        raise moonlib.MoonlibError("时间戳边距不能是负数。")
    offset = _f(value, "utc_offset_hours", 0.0)
    return {"corner": corner, "margin_px": int(round(margin)),
            "utc_offset_hours": float(offset)}


#: The style keys the page sends for animation labels, and what a request that
#: predates one of them gets.  The numbers are screen pixels at the page's 13 px
#: reference font; :mod:`moonlib.labelpaint` scales them to each frame.
_ANIMATION_LABEL_STYLE = {
    "text_color": "#eef2ff",
    "text_stroke": "#0c0e14",
    "text_stroke_width": 2.0,
    "marker_stroke": "#0c0e14",
    "marker_stroke_width": 1.0,
    "outline_color": "#b4d6ff",
    "outline_width": 1.0,
    "outline_style": "solid",
}


def _animation_annotations(value: Any) -> Dict[str, Any]:
    """The 地貌 block of an animation request, defaults filled in.

    The catalogue projection stays on the server -- it needs every frame's camera
    and the gazetteer -- while the *look* is the page's, so this is the hand-off
    point between the two.  An unknown class or an unsupported language is
    refused here rather than halfway through a run, and a missing Pillow or font
    fails the request before the render slot is taken.
    """
    if not value or not isinstance(value, dict) or not value.get("on"):
        return {"on": False}
    language = str(value.get("language") or DEFAULT_LANGUAGE)
    if language not in moonlib.LANGUAGES:
        raise moonlib.MoonlibError(
            f"动画标注的语言只能是 {'/'.join(moonlib.LANGUAGES)}（收到 {language!r}）。"
        )
    classes = value.get("classes")
    if classes is not None:
        if not isinstance(classes, (list, tuple)):
            raise moonlib.MoonlibError("动画标注的 classes 必须是分类 key 的列表。")
        classes = [str(key) for key in classes]
        unknown = sorted(set(classes) - set(FEATURE_CLASSES))
        if unknown:
            raise moonlib.MoonlibError(
                f"动画标注收到未知分类 {unknown[0]!r}；可选：{', '.join(FEATURE_CLASSES)}。"
            )
    style = {}
    for key, default in _ANIMATION_LABEL_STYLE.items():
        raw = value.get(key, default)
        style[key] = str(raw) if isinstance(default, str) else _f(value, key, float(default))
    style["text_stroke_width"] = max(0.0, min(8.0, style["text_stroke_width"]))
    style["marker_stroke_width"] = max(0.0, min(4.0, style["marker_stroke_width"]))
    style["outline_width"] = max(0.0, min(6.0, style["outline_width"]))
    style["outline_style"] = (
        style["outline_style"] if style["outline_style"] in ("solid", "dash", "dot", "none")
        else "solid"
    )
    palette = value.get("class_colors")
    if not isinstance(palette, dict):
        palette = {}
    style["class_colors"] = {
        str(key): str(colour) for key, colour in palette.items()
        if str(key) in FEATURE_CLASSES and isinstance(colour, str)
    }
    style["uniform"] = bool(value.get("uniform"))
    style["bold"] = bool(value.get("bold"))
    style["mountain_outlines"] = bool(value.get("mountain_outlines", True))
    style["linear_outlines"] = bool(value.get("linear_outlines", True))
    satellite = str(value.get("satellite") or "full")
    if satellite not in ("full", "letter"):
        satellite = "full"
    try:
        import PIL  # noqa: F401
    except ImportError as error:  # pragma: no cover - install dependent
        raise moonlib.MoonlibError(
            "动画的「地貌」需要 Pillow；安装 `pip install -e '.[video]'` 后重试。"
        ) from error
    find_label_font(bool(style["bold"]))
    return {
        "on": True,
        "lock": bool(value.get("lock")),
        "language": language,
        "classes": classes,
        "only_illuminated": bool(value.get("only_illuminated", True)),
        "labels": max(0, int(_f(value, "labels", DEFAULT_LABELS))),
        "min_radius_px": max(0.0, _f(value, "min_radius_px", DEFAULT_MIN_RADIUS_PX)),
        "outline_min_radius_px": max(
            0.0, _f(value, "outline_min_radius_px", DEFAULT_OUTLINE_RADIUS_PX)
        ),
        "font_px": max(6.0, min(400.0, _f(value, "font_px", DEFAULT_LABEL_FONT_PX))),
        "crater_emphasis": max(
            0.0, min(8.0, _f(value, "crater_emphasis", 1.5))
        ),
        "satellite": satellite,
        "satellites": bool(value.get("satellites", True)),
        "crater_suffix": bool(value.get("crater_suffix", False)),
        "avoid_overlap": bool(value.get("avoid_overlap", True)),
        "lunar100": bool(value.get("lunar100", False)),
        "region": bool(value.get("region", False)),
        "style": style,
    }


class _AnimationLabelPainter:
    """Draw one animation frame's landform names, using that frame's camera.

    An unlocked run lays every frame out for its own instant: the terminator
    moves, features cross the limb, and the names have to follow.  A locked run
    keeps the first layout for the whole file -- the right answer for a short
    clip where names that jump between frames read as a defect.
    """

    def __init__(self, service: Any, spec: Dict[str, Any], settings: Any,
                 region: Optional[Dict[str, Any]],
                 processing: Optional[Dict[str, Any]]) -> None:
        self._service = service
        self._spec = spec
        self._settings = settings
        self._region = region
        self._rotation = float((processing or {}).get("rotation_deg") or 0.0)
        self._mirror = str((processing or {}).get("mirror") or "none")
        # The layout is always computed from *every* feature, lit or not.  If
        # the candidate set itself followed the terminator, a name would enter
        # and leave the arrangement as the light moved, and the avoidance
        # algorithm would find a different set of slots every frame -- the
        # labels visibly jumped back and forth.  Layout is now a function of
        # the camera only; the lit/dark switch is applied to the finished plan.
        self._only_illuminated = bool(spec["only_illuminated"])
        self._options = {
            "max_labels": spec["labels"],
            "min_radius_px": spec["min_radius_px"],
            "outline_min_radius_px": spec["outline_min_radius_px"],
            "font_px": spec["font_px"],
            "crater_emphasis": spec.get("crater_emphasis", 1.5),
            "language": spec["language"],
            "classes": spec["classes"],
            "only_illuminated": False,
            "satellite": spec.get("satellite", "full"),
            "satellites": bool(spec.get("satellites", True)),
            "crater_suffix": bool(spec.get("crater_suffix", False)),
            "avoid_overlap": spec.get("avoid_overlap", True),
            "lunar100": bool(spec.get("lunar100", False)),
            "region": bool(spec.get("region", False)),
        }
        self._frozen = None
        #: Per-feature caption offsets from the previous frame.  They are the
        #: temporal half of the layout: the planner still recomputes every
        #: frame (so names follow the ground), but a name that can keep its
        #: side of the marker does, instead of jumping to another free slot.
        self._preferred: Dict[str, Any] = {}
        self._size: Optional[Tuple[int, int]] = None

    def _projection(self, item: Any, width: int, height: int) -> Any:
        view = getattr(getattr(item, "render", None), "view", None)
        if view is None:
            raise moonlib.MoonlibError("动画的「地貌」需要每一帧的相机，但这一帧没有。")
        if self._region is not None:
            rendered = getattr(item.render, "region", None)
            if rendered is None:
                raise moonlib.MoonlibError("动画的「地貌」在近景帧上找不到选框信息。")
            # The frame may have been traced against a finer regional window
            # than the global pyramid; the labels have to stand on that same
            # ground and aim at the height the renderer actually used.
            terrain = getattr(item.render, "terrain", None) or self._service.terrain()
            return region_frame(
                view,
                rendered.lon_deg,
                rendered.lat_deg,
                rendered.span_km,
                int(width),
                int(height),
                rotation_deg=float(self._region.get("rotation_deg") or 0.0),
                terrain=terrain,
                target_elevation_km=getattr(rendered, "target_elevation_km", None),
            )
        stats = getattr(item.render, "stats", None) or {}
        diameter = stats.get("apparent_diameter_pixels")
        fraction = (float(diameter) / min(self._settings.width, self._settings.height)
                    if diameter is not None else float(self._settings.disk_fraction))
        return disk_frame(view, int(width), int(height), disk_fraction=fraction)

    def _plan(self, item: Any, width: int, height: int,
              projection: Optional[Any] = None) -> Any:
        projection = projection or self._projection(item, width, height)
        terrain = self._service.terrain()
        return plan_annotations(
            projection, self._service.catalogue(), terrain=terrain,
            preferred=self._preferred,
            **self._options,
        )

    def _apply_light(self, plan: Any, projection: Any) -> Any:
        """Show only the labels the current frame actually has lit.

        The positions came from the all-features layout, so removing a dark
        name leaves its slot empty instead of moving every other name.  With
        暗面 on, the names stay and only their faded/opaque state changes.
        """
        items = tuple(plan.items)
        if not items:
            return plan
        projected = projection.project(
            [float(item.lat_deg) for item in items],
            [float(item.lon_deg) for item in items],
        )
        facing = np.asarray(projected["facing"], dtype=bool)
        x = np.asarray(projected["x"], dtype=np.float64)
        y = np.asarray(projected["y"], dtype=np.float64)
        incidence = np.asarray(projected["incidence_deg"], dtype=np.float64)
        inside = (
            facing
            & (x >= 0.0) & (x <= float(projection.width) - 1.0)
            & (y >= 0.0) & (y <= float(projection.height) - 1.0)
        )
        lit = inside & (incidence < 90.0)
        if self._only_illuminated:
            kept = tuple(item for index, item in enumerate(items) if lit[index])
            return plan if len(kept) == len(items) else replace(plan, items=kept)
        # 暗面 on: keep every name, but let the painter fade the ones that are
        # currently in shadow rather than using the first frame's answer.
        updated = tuple(
            replace(item, illuminated=bool(lit[index]))
            for index, item in enumerate(items)
        )
        return replace(plan, items=updated)

    def __call__(self, item: Any, frame: Any) -> Any:
        shape = np.asarray(frame).shape
        if len(shape) < 2:
            return frame
        height, width = int(shape[0]), int(shape[1])
        if self._size != (width, height):
            self._preferred = {}
            self._size = (width, height)
        projection = self._projection(item, width, height)
        plan = self._frozen
        if plan is None or int(plan.frame.width) != width or int(plan.frame.height) != height:
            plan = self._plan(item, width, height, projection)
            if self._spec.get("lock"):
                self._frozen = plan
            else:
                self._preferred = {
                    str(entry.name_en): (float(entry.label_x) - float(entry.x),
                                         float(entry.label_y) - float(entry.y))
                    for entry in plan.items if entry.label_x is not None
                }
        plan = self._apply_light(plan, projection)
        return paint_annotation_plan(
            frame, plan,
            style=self._spec["style"],
            rotation_deg=self._rotation,
            mirror=self._mirror,
        )



def _sharpen_radius(processing: Dict[str, Any],
                    arcsec_per_pixel: Optional[float]) -> Dict[str, Any]:
    """锐化半径, as the unsharp mask's width.

    The page states it the way a reader judges it -- how many *pixels* wide the
    halo is -- and the optics work in arcseconds.  Those are the same statement
    once the plate scale is known, and the plate scale belongs to the frame, so
    the conversion happens here rather than in the page (which would have to
    guess it before the first render).  ``sharpen_radius_px`` is the page's key;
    ``sharpen_radius_arcsec`` is still accepted directly, and ``sharpen_radius``
    (a multiple of the seeing) is kept as the fallback for callers that predate
    both -- a hand-written .conf, or the CLI's own payload.
    """
    direct = _opt_f(processing, "sharpen_radius_arcsec")
    pixels = _opt_f(processing, "sharpen_radius_px")
    if direct is None and pixels is not None and arcsec_per_pixel:
        direct = max(0.02, float(pixels) * float(arcsec_per_pixel))
    return {
        "sharpen_radius_factor": _f(processing, "sharpen_radius", 1.2),
        "sharpen_radius_arcsec": direct,
    }


def _processing_extras(processing: Dict[str, Any]) -> Dict[str, Any]:
    """The processing controls that are not the mask radius.

    Kept in one place because a still and an animation frame must read the same
    page payload the same way; the two used to duplicate this list, and a new
    control could reach one path and silently miss the other.
    """
    method = str(processing.get("sharpen_method") or "gaussian").strip().lower()
    if method not in ("gaussian", "wavelet", "wavelets"):
        method = "gaussian"
    levels = int(round(max(1.0, min(6.0, _f(processing, "sharpen_levels", 4.0)))))
    share = _opt_f(processing, "diffraction_share")
    if share is not None:
        share = max(0.0, min(1.0, float(share)))
    return {
        "diffraction_radius_px": _opt_f(processing, "diffraction_radius_px"),
        "diffraction_width_px": _opt_f(processing, "diffraction_width_px"),
        "diffraction_asymmetry": max(
            0.0, min(1.0, _f(processing, "diffraction_asymmetry", 0.75))
        ),
        "diffraction_share": share,
        "sharpen_method": method,
        "sharpen_levels": levels,
        "contrast": _f(processing, "contrast", 1.0),
        "brightness": _f(processing, "brightness", 0.0),
    }

def noise_seed(render_id: Optional[str], photons: Optional[float],
               sigma: float) -> Optional[int]:
    """A seed that changes with the noise settings and with nothing else.

    The page re-processes the cached frame on every slider move.  Drawing fresh
    grain each time would make the picture boil while the *sharpening* slider is
    dragged, which reads as a bug; keying the seed on the frame and the two
    noise parameters means the grain is redrawn exactly when the user asks for
    different noise.
    """
    if not photons and not sigma:
        return None
    key = f"{render_id}|{photons}|{sigma}".encode("utf-8")
    return int.from_bytes(hashlib.blake2b(key, digest_size=4).digest(), "big")


def feature_index(catalogue: Sequence[Any]) -> Dict[str, Any]:
    """The catalogue, flattened for the page's search box.

    One row per named feature with everything a search result has to say --
    both names, where it is, how big it is, which class it belongs to -- so the
    page can filter 9 000 names without a round trip per keystroke.  Classes are
    listed with their counts and labels in the same payload, which is also how
    the page learns the taxonomy instead of hard-coding it.
    """
    rows = []
    for feature in catalogue:
        kind_class = feature_class(feature.kind, feature.diameter_km)
        rows.append({
            "en": feature.name_en,
            # The Lunar 100 search row is English-only for the same reason the
            # annotation caption is: the list's own names are the English ones.
            "zh": "" if kind_class == "lunar100" else (feature.name_zh or ""),
            "lat": round(float(feature.lat_deg), 4),
            "lon": round(float(feature.lon_deg), 4),
            "km": round(float(feature.diameter_km), 2),
            "class": kind_class,
        })
    counts: Dict[str, int] = {}
    for row in rows:
        counts[row["class"]] = counts.get(row["class"], 0) + 1
    return {
        "features": rows,
        "classes": [
            {"key": key, "zh": CLASS_LABELS[key][0], "en": CLASS_LABELS[key][1],
             "count": counts.get(key, 0)}
            for key in FEATURE_CLASSES
            if counts.get(key, 0)
        ],
        "count": len(rows),
    }

# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def encode_png(image: np.ndarray) -> bytes:
    from moonlib.plotting import encode_png as _encode

    return _encode(image)


def _data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


@lru_cache(maxsize=24)
def _principal_phases_in_month(year: int, month: int) -> Tuple[Any, ...]:
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = (start + timedelta(days=32)).replace(day=1)
    margin = timedelta(days=35)
    try:
        return tuple(moonlib.find_phase_events((start - margin, end + margin)))
    except moonlib.MoonlibError:
        return ()


def _neighboring_phases(value: datetime) -> Dict[str, Dict[str, str]]:
    previous: Dict[str, str] = {}
    following: Dict[str, str] = {}
    for phase in _principal_phases_in_month(value.year, value.month):
        if phase.when_utc < value:
            previous[phase.kind.value] = phase.when_utc.isoformat()
        elif phase.when_utc > value:
            following.setdefault(phase.kind.value, phase.when_utc.isoformat())
    return {"previous": previous, "next": following}


def disk_payload(image: Any, geometry: Dict[str, Any],
                 cancel: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
    """The body of ``/api/disk``: the picture, the geometry, and the gain map.

    The gain map travels at the **top level**, not inside ``geometry``.  It is a
    second picture rather than a measurement, and leaving it in the geometry
    block is exactly how the page ended up sending a null one: the client read
    ``payload.hdr``, the server had written ``payload.geometry.hdr``, and the
    failure surfaced as "the base image is not a data URL".
    """
    _check_disk_cancelled(cancel)
    if isinstance(image, np.ndarray):
        png = encode_png(image)
    else:
        with _DiskEncodeBuffer(cancel) as buffer:
            image.save(buffer, format="PNG")
            png = buffer.getvalue()
    _check_disk_cancelled(cancel)
    body: Dict[str, Any] = {"geometry": geometry, "image": _data_url(png)}
    gain = geometry.pop("hdr", None)
    if gain is not None:
        body["hdr"] = gain
    return body


class _DiskEncodeBuffer(io.BytesIO):
    """Release an image encode between writes when its request is gone."""

    def __init__(self, cancel: Optional[Callable[[], bool]]) -> None:
        super().__init__()
        self.cancel = cancel

    def write(self, data: bytes) -> int:
        _check_disk_cancelled(self.cancel)
        return super().write(data)


def _disk_pil_image(image: Any, cancel: Optional[Callable[[], bool]] = None) -> Any:
    from PIL import Image

    if not isinstance(image, np.ndarray):
        return image
    raw = Image.new("RGB", (image.shape[1], image.shape[0]))
    for y in range(0, image.shape[0], 128):
        _check_disk_cancelled(cancel)
        band = np.rint(np.clip(image[y:y + 128], 0.0, 1.0) * 255).astype(np.uint8)
        raw.paste(Image.fromarray(band).convert("RGB"), (0, y))
    return raw


def _scale_disk_image(image: Any, scale: float, fill=0) -> Any:
    from PIL import Image

    width, height = image.size
    scaled = image.resize((max(1, round(width * scale)), max(1, round(height * scale))),
                          Image.Resampling.LANCZOS)
    frame = Image.new(image.mode, image.size, fill)
    frame.paste(scaled, ((width - scaled.width) // 2, (height - scaled.height) // 2))
    return frame


def _encode_disk_export(image: Any, geometry: Dict[str, Any],
                        options: Dict[str, Any],
                        cancel: Optional[Callable[[], bool]] = None) -> Tuple[bytes, str, Optional[bytes]]:
    from PIL import Image, ImageFilter

    _check_disk_cancelled(cancel)
    raw = _disk_pil_image(image, cancel)
    if _transparent_disk(options) and raw.mode != "RGBA":
        raise moonlib.MoonlibError("透明背景需要用当前全月面重新渲染。")
    source = raw
    width = int(_f(options, "width", raw.width))
    if width != raw.width:
        if not MIN_PX <= width <= raw.width:
            raise moonlib.MoonlibError("保存分辨率须介于 64 px 和当前分辨率之间。")
        raw = raw.resize((width, width), Image.Resampling.LANCZOS)

    preview = None
    if options.get("preview") and raw.width <= MAX_DISK_PX:
        base = raw
        if raw.mode == "RGBA":
            base = Image.new("RGB", raw.size)
            base.paste(raw, mask=raw.getchannel("A"))
        with _DiskEncodeBuffer(cancel) as buffer:
            base.save(buffer, format="PNG")
            preview = buffer.getvalue()
    _check_disk_cancelled(cancel)

    dx = int(max(-raw.width, min(raw.width, _f(options, "shift_x", 0))))
    if options.get("centre_lit") and "shift_x" not in options:
        sample = raw.resize((512, 512), Image.Resampling.BOX).convert("L")
        pixels = np.asarray(sample, dtype=np.float64)
        mass = np.maximum(0, pixels - 3).sum(axis=0)
        if mass.sum() > 0 and pixels.max() >= 6:
            centre = float(np.dot(mass, np.arange(512) + 0.5) / mass.sum())
            dx = int(round((centre - 256) * raw.width / 1024))
    if dx:
        shifted = Image.new(raw.mode, raw.size)
        shifted.paste(raw, (-dx, 0))
        raw = shifted
    smooth = max(0.0, min(1.8, _f(options, "smooth", 0.0)))
    if smooth:
        blur = ImageFilter.GaussianBlur(smooth * raw.width / source.width)
        raw = (raw.convert("RGBa").filter(blur).convert("RGBA")
               if raw.mode == "RGBA" else raw.filter(blur))
    if options.get("overlay"):
        overlay = _decode_data_url(options["overlay"], "RGBA", "the full-disk annotations")
        for top in range(0, raw.height, 512):
            _check_disk_cancelled(cancel)
            bottom = min(top + 512, raw.height)
            box = (0, top * overlay.height / raw.height, overlay.width,
                   bottom * overlay.height / raw.height)
            band = overlay.resize((raw.width, bottom - top), Image.Resampling.LANCZOS, box=box)
            if raw.mode == "RGBA":
                raw.alpha_composite(band, (0, top))
            else:
                raw.paste(band, (0, top), band.getchannel("A"))

    gain = geometry.pop("export_gain", None)
    cached_gain = options.get("hdr") or {}
    if gain is None and cached_gain.get("gain") and cached_gain.get("metadata"):
        gain_image = _decode_data_url(cached_gain["gain"], "L", "the full-disk gain map")
        gain = _gain_map_from_metadata(np.asarray(gain_image, dtype=np.float32) / 255,
                                       cached_gain["metadata"])
    diameter = _f(geometry, "angular_diameter_deg", 0)
    angular_scale = options.get("angular_scale")
    if "angular_scale" in options and angular_scale is None and diameter > 0:
        angular_scale = diameter * 60 / 34
    scale = max(0.05, min(2.0, _finite(angular_scale, 1.0)))
    if scale != 1.0:
        raw = _scale_disk_image(raw, scale)
    _check_disk_cancelled(cancel)
    if gain is not None:
        metadata = moonlib.gain_map_metadata(gain)
        gain_data = gain.data
        if gain_data.shape != (raw.height, raw.width):
            gain_data = _resize_gain(gain_data, (raw.height, raw.width))
        if dx:
            gain_data = _shift_gain(gain_data, dx, 0)
        if scale != 1.0:
            gain_data = np.asarray(_scale_disk_image(Image.fromarray(gain_data), scale, fill=0))
        gain = _gain_map_from_metadata(gain_data, metadata)
        with tempfile.TemporaryDirectory(prefix="moonlib-hdr-") as directory:
            path = Path(directory) / "hdr.jpg"
            sdr = np.asarray(raw, dtype=np.float32) / 255.0
            _check_disk_cancelled(cancel)
            moonlib.write_gain_map_jpeg(path, sdr, gain, quality=95, metadata=metadata)
            _check_disk_cancelled(cancel)
            return path.read_bytes(), "image/jpeg", preview

    fmt, mime, settings = {
        "jpg": ("JPEG", "image/jpeg", {"quality": 95}),
        "tif": ("TIFF", "image/tiff", {"compression": "tiff_deflate"}),
    }.get(options.get("format"), ("PNG", "image/png", {}))
    with _DiskEncodeBuffer(cancel) as body:
        raw.save(body, format=fmt, **settings)
        _check_disk_cancelled(cancel)
        return body.getvalue(), mime, preview


def _decode_data_url(url: Any, mode: str = "RGB", what: str = "the image") -> Any:
    """Pillow image from a ``data:`` URL, whatever the browser encoded it with.

    *what* names the field in the error: "the base image is not a data URL" and
    "the gain map is not a data URL" are different bugs, and a message that
    always blames the base sends the reader to the wrong end of the request.
    """
    text = str(url or "")
    if not text.startswith("data:") or "," not in text:
        raise moonlib.MoonlibError(f"expected a data: URL for {what}.")
    from PIL import Image

    head, body = text.split(",", 1)
    raw = base64.b64decode(body) if ";base64" in head else body.encode("utf-8")
    try:
        return Image.open(io.BytesIO(raw)).convert(mode)
    except Exception as error:
        raise moonlib.MoonlibError(f"{what} could not be decoded: {error}") from error


def _resize_gain(data: np.ndarray, shape: Tuple[int, int]) -> np.ndarray:
    """Resize an encoded gain map, in the log2 domain it is stored in.

    The encoded value is affine in log2(gain), so interpolating the encoded
    numbers *is* interpolating the gain; resampling the ratio instead would
    darken every highlight it touched.
    """
    from PIL import Image

    image = Image.fromarray(np.clip(data, 0.0, 1.0).astype(np.float32))
    image = image.resize((int(shape[1]), int(shape[0])), Image.BILINEAR)
    return np.asarray(image, dtype=np.float32)


def _gain_map_from_metadata(data: np.ndarray, metadata: Dict[str, Any]):
    """Rebuild the library's GainMap from the block the render reported.

    Both spellings are accepted: the XMP names the file itself carries, and the
    library's own field names.
    """
    missing = object()

    def field(*names: str, default: Any = missing) -> Any:
        for name in names:
            if name in metadata and metadata[name] is not None:
                return float(metadata[name])
        if default is missing:
            raise moonlib.MoonlibError(f"the HDR metadata is missing {names[0]!r}.")
        return default

    return moonlib.GainMap(
        data=np.asarray(data, dtype=np.float32),
        min_log2=field("GainMapMin", "min_log2"),
        max_log2=field("GainMapMax", "max_log2"),
        gamma=field("Gamma", "gamma", default=1.0),
        offset_sdr=field("OffsetSDR", "offset_sdr", default=1.0 / 64.0),
        offset_hdr=field("OffsetHDR", "offset_hdr", default=1.0 / 64.0),
        capacity_min=field("HDRCapacityMin", "capacity_min", default=0.0),
        capacity_max=field("HDRCapacityMax", "capacity_max", default=None),
    )


def _shift_gain(data: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """Translate the gain map by whole pixels: ``out[y, x] = data[y+dy, x+dx]``.

    The page may centre the picture on the lit part before saving, which draws
    the base at ``(-dx, -dy)``; the gain map describes the *same* pixels, so it
    has to move with it or every highlight would land beside its own shadow.
    What moves in is empty background, and the gain there is the lowest one --
    no boost -- rather than whatever was left in the buffer.
    """
    if not dx and not dy:
        return data
    out = np.zeros_like(data)
    height, width = data.shape[0], data.shape[1]
    y0, y1 = max(0, -dy), min(height, height - dy)
    x0, x1 = max(0, -dx), min(width, width - dx)
    if y1 > y0 and x1 > x0:
        out[y0:y1, x0:x1] = data[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
    return out


def _globe_filename(
    request: Dict[str, Any], info: Dict[str, Any], extension: str
) -> str:
    when = (request.get("when") or {}).get("at") or "now"
    stamp = re.sub(r"[^0-9]", "", str(when))[:12] or "now"
    return f"moon-globe-{stamp}.{extension.lstrip('.')}"


def _model_filename(
    request: Dict[str, Any], info: Dict[str, Any], extension: str
) -> str:
    when = info.get("photo_utc") or (request.get("when") or {}).get("at") or "now"
    stamp = re.sub(r"[^0-9]", "", str(when))[:12] or "now"
    lat = float(info.get("lat_deg") or 0.0)
    lon = float(info.get("lon_deg") or 0.0)
    return (
        f"moon-3d-{stamp}-{lat:.1f}_{lon:.1f}."
        f"{extension.lstrip('.')}"
    )


def page_with_defaults(settings: Dict[str, Any]) -> str:
    """The page with root default.conf injected before app.js runs."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    encoded = json.dumps(settings or {}, ensure_ascii=False).replace(
        "<", "\\u003c")
    injection = (
        "<script>window.__MOON_DEFAULT_SETTINGS__ = "
        f"{encoded};</script>\n</head>"
    )
    return html.replace("</head>", injection, 1)


class Handler(BaseHTTPRequestHandler):
    service: MoonService = None  # type: ignore[assignment]
    server_version = "moonlib-web"

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter
        sys.stderr.write("  %s\n" % (fmt % args))

    # -- helpers --------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str,
              filename: Optional[str] = None,
              extra_headers: Optional[Dict[str, str]] = None) -> None:
        # The whole response is inside the guard, not only the body write: a
        # page refresh between `send_response` and `end_headers` raises
        # BrokenPipeError from `flush_headers`, which used to fall through to
        # the generic handler and try to send a 500 to a dead socket.
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            if filename:
                # The animation is a file the reader asked for, so the browser
                # must save it under a name rather than render it in a tab.
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{filename}"'
                )
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # pragma: no cover - browser went away
            # A page refresh while a large JSON or PNG is on the wire is not a
            # server error: the peer closed the socket and there is nobody left
            # to read a 500.  Treat it as the end of this request.
            pass

    def _json(self, status: int, payload: Dict[str, Any]) -> None:
        # ``allow_nan=False`` is the point, not a detail: without it Python
        # writes the bare token ``NaN``, which is not JSON, and ``JSON.parse``
        # in the browser then rejects the whole response.  The failure appears
        # as a page that silently stops updating, with nothing in the terminal
        # to explain it.  The library already translates its "not applicable"
        # NaN sentinels at the model boundary, so reaching this guard means a
        # payload was built outside that boundary -- and it should be loud.
        self._send(
            status,
            json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _disk_export(self, image: Any, geometry: Dict[str, Any],
                     options: Dict[str, Any]) -> None:
        body, mime, preview = _encode_disk_export(image, geometry, options, self._client_gone)
        if self._client_gone(force=True):
            return
        if options.get("download_only"):
            return self._send(200, body, mime)
        payload = {"export": "data:" + mime + ";base64," + base64.b64encode(body).decode("ascii"),
                   "geometry": geometry}
        if preview is not None:
            payload["image"] = _data_url(preview)
        return self._json(200, payload)

    def _body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as error:
            raise moonlib.MoonlibError(f"Malformed JSON body: {error}") from error

    def _client_gone(self, *, force: bool = False) -> bool:
        """Whether the peer has closed the connection.

        Polled by long renders through their cancel predicate.  A socket that
        is readable with ``recv(MSG_PEEK) == b""`` has reached EOF; a readable
        socket with data is a pipelined request and is not a disconnect.  The
        check is throttled because it is a syscall on the render's hot path.
        """
        now = time.monotonic()
        checked = getattr(self, "_client_gone_at", 0.0)
        if not force and now - checked < 0.25:
            return bool(getattr(self, "_client_gone_value", False))
        self._client_gone_at = now
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                gone = False
            else:
                gone = self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            gone = True
        self._client_gone_value = gone
        return gone

    # -- routes ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html", "/ui-preview", "/ui-preview/"):
            # The defaults are injected before app.js runs: the first render
            # already uses them, with no flash of the markup's old values.
            defaults = self.service.default_settings().get("settings") or {}
            html = page_with_defaults(defaults)
            return self._send(200, html.encode("utf-8"),
                              "text/html; charset=utf-8")
        if path.startswith("/static/"):
            name = Path(path).name
            suffix = Path(name).suffix.lower()
            kind = {
                ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".html": "text/html; charset=utf-8",
                ".png": "image/png",
                ".svg": "image/svg+xml",
            }.get(suffix, "application/octet-stream")
            return self._file(STATIC / name, kind)
        if path == "/api/health":
            return self._json(200, {
                "ok": True,
                "limits": self.service.limits(),
                "data_sources": self.service.data_sources(),
                "terrain_rebuild": self.service.terrain_rebuild_status(),
            })
        if path == "/api/ephemeris":
            return self._json(200, self.service.ephemeris())
        if path == "/api/terrain/rebuild":
            return self._json(200, self.service.terrain_rebuild_status())
        if path == "/api/features":
            return self._json(200, self.service.features())
        if path == "/api/globe-texture":
            query = parse_qs(urlparse(self.path).query)
            def first(name, default=""):
                return query.get(name, [default])[0]
            try:
                width = int(float(first("width", "1024")))
            except ValueError:
                width = 1024
            when = {
                "at": first("at", ""),
                "tz_offset_hours": float(first("tz", "8") or 8),
                "observer": {
                    "lat": float(first("lat", "30") or 30),
                    "lon": float(first("lon", "120") or 120),
                },
            }
            try:
                manual_sun = json.loads(first("manual_sun", "null"))
                png = self.service.globe_texture({"when": when, "manual_sun": manual_sun}, width)
            except (ValueError, moonlib.MoonlibError) as error:
                return self._json(400, {"error": str(error)})
            return self._send(200, png, "image/png")
        if path == "/api/settings":
            return self._json(200, self.service.settings.list())
        if path == "/api/settings/default":
            return self._json(200, self.service.default_settings())
        if path == "/api/clair-obscur":
            return self._json(200, self.service.clair_obscur_catalogue())
        if path == "/api/clair-obscur/editor":
            try:
                return self._json(200, self.service.clair_editor())
            except (OSError, ValueError, csv.Error, moonlib.MoonlibError) as error:
                return self._json(400, {"error": str(error)})
        match = re.fullmatch(r"/api/patch/(\d+)", path)
        if match:
            return self._json(200, self.service.patch_status(match.group(1)))
        match = re.fullmatch(r"/api/animation/(\d+)(?:/(file|frames))?", path)
        if match:
            job_id = match.group(1)
            if match.group(2):
                # The MP4 itself: a real file, not a data URL, because an
                # animation is tens of megabytes and base64 would inflate it.
                try:
                    file_path = self.service.animation_file(job_id, archive=match.group(2) == "frames")
                except moonlib.MoonlibError as error:
                    return self._json(404, {"error": str(error)})
                content_type = "application/zip" if file_path.suffix == ".zip" else "video/mp4"
                return self._attachment(file_path, content_type)
            return self._json(200, self.service.animation_status(job_id))
        return self._json(404, {"error": f"no route {path}"})

    def _attachment(self, path: Path, content_type: str) -> None:
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            return self._json(404, {"error": "下载文件已清理。"})
        try:
            with handle:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
                self.send_header("Content-Length", str(os.fstat(handle.fileno()).st_size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(handle, self.wfile, length=256 * 1024)
        except ConnectionError:
            pass

    def _file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            return self._json(404, {"error": f"missing {path.name}"})
        self._send(200, path.read_bytes(), content_type)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        self._client_gone_at = 0.0
        self._client_gone_value = False
        try:
            request = self._body()
            if path == "/api/disk":
                if self._client_gone(force=True):
                    return
                preview = request.get("preview") or {}
                image, geometry = self.service.disk(
                    request,
                    int(_f(preview, "width", PREVIEW_WIDTH)),
                    int(_f(preview, "samples", PREVIEW_SAMPLES)),
                    int(_f(preview, "shadow_steps", PREVIEW_SHADOW_STEPS)),
                    cancel=self._client_gone,
                    uncapped=bool(request.get("uncapped")),
                )
                export = request.get("large_export")
                if isinstance(export, dict):
                    return self._disk_export(image, geometry, export)
                payload = disk_payload(image, geometry, self._client_gone)
                if self._client_gone(force=True):
                    return
                return self._json(200, payload)
            if path == "/api/disk/export":
                image = _decode_data_url(request.get("base"), "RGB", "the full-disk image")
                return self._disk_export(image, {}, request.get("large_export") or {})
            if path == "/api/region":
                image, info, render_id, raw = self.service.region(
                    request, cancel=self._client_gone
                )
                return self._json(
                    200,
                    {"info": info, "render_id": render_id,
                     "image": _data_url(encode_png(image)),
                     "image_raw": _data_url(encode_png(raw))},
                )
            if path == "/api/moon/glb":
                data, info, content_type = self.service.whole_moon_glb(request)
                filename = _globe_filename(request, info, "glb")
                model_info = quote(
                    json.dumps(info, ensure_ascii=False, separators=(",", ":")),
                    safe="",
                )
                return self._send(
                    200, data, content_type, filename=filename,
                    extra_headers={"X-Moonlib-Mesh-Info": model_info},
                )
            if path == "/api/moon/blender":
                data, info, content_type = self.service.whole_moon_blender(request)
                filename = _globe_filename(request, info, "blend")
                model_info = quote(
                    json.dumps(info, ensure_ascii=False, separators=(",", ":")),
                    safe="",
                )
                return self._send(
                    200, data, content_type, filename=filename,
                    extra_headers={"X-Moonlib-Mesh-Info": model_info},
                )
            if path == "/api/mesh/blender":
                data, info, content_type = self.service.blender_preview(request)
                filename = _model_filename(request, info, "blend")
                model_info = quote(
                    json.dumps(info, ensure_ascii=False, separators=(",", ":")),
                    safe="",
                )
                return self._send(
                    200, data, content_type, filename=filename,
                    extra_headers={"X-Moonlib-Mesh-Info": model_info},
                )
            if path == "/api/mesh/file":
                data, info, content_type = self.service.mesh_file(request)
                extension = "glb" if content_type == "model/gltf-binary" else "stl"
                filename = _model_filename(request, info, extension)
                model_info = quote(
                    json.dumps(info, ensure_ascii=False, separators=(",", ":")),
                    safe="",
                )
                return self._send(
                    200, data, content_type, filename=filename,
                    extra_headers={"X-Moonlib-Mesh-Info": model_info},
                )
            if path == "/api/mesh":
                return self._json(200, self.service.mesh(request))
            if path == "/api/sky":
                # Samples, not a picture: the window draws, re-ranges and
                # labels the same tracks without another round trip.
                return self._json(200, self.service.sky(request))
            if path == "/api/planet-track":
                return self._json(200, self.service.planet_track(request))
            if path == "/api/curve":
                return self._json(200, self.service.curve(request))
            if path == "/api/surface-sun":
                return self._json(200, self.service.surface_sun(request))
            if path == "/api/moon-info":
                return self._json(200, self.service.moon_info(request))
            if path == "/api/moon-report":
                return self._json(200, self.service.moon_report(request))
            if path == "/api/calculator":
                return self._json(200, self.service.calculator(request))
            if path == "/api/ephemeris":
                return self._json(200, self.service.set_ephemeris(request))
            if path == "/api/cancel":
                # 终止: the page stops waiting *and* says so.  The render polls
                # this between bands, which is the difference between a button
                # that stops the work and one that only stops watching it.
                return self._json(200, self.service.cancel())
            finished = re.fullmatch(r"/api/animation/(\d+)/finish", path)
            if finished:
                # 立即保存: stop after the current frame and encode the rest.
                return self._json(200, self.service.finish_animation(finished.group(1)))
            if path == "/api/psf":
                return self._json(200, self.service.psf_defaults(request))
            if path == "/api/process":
                image, info = self.service.process(request)
                body = {"info": info, "image": _data_url(encode_png(image))}
                if request.get("raw"):
                    # The geometry pane is the same frame without the treatment,
                    # so a change of orientation has to update both.  Asking for
                    # both here means one round trip instead of two, and the page
                    # never has to reproduce the identity settings.
                    raw, _ = self.service.process(
                        {**request,
                         "processing": self.service.identity_processing(request)}
                    )
                    body["image_raw"] = _data_url(encode_png(raw))
                return self._json(200, body)
            if path == "/api/annotations":
                return self._json(200, self.service.annotations(request))
            if path == "/api/profile":
                return self._json(200, self.service.profile(request))
            if path == "/api/features":
                return self._json(200, self.service.features())
            if path == "/api/crescents":
                return self._json(200, self.service.crescents(request))
            if path == "/api/birthday":
                return self._json(200, self.service.birthday_moon(request))
            if path == "/api/events":
                return self._json(200, self.service.events(request))
            if path == "/api/animation":
                return self._json(200, self.service.animation(request))
            if path == "/api/source":
                return self._json(200, self.service.set_data_source(request))
            if path == "/api/pyramid":
                return self._json(200, self.service.set_pyramid(request))
            if path == "/api/terrain/rebuild":
                return self._json(200, self.service.start_terrain_rebuild(request))
            match = re.fullmatch(r"/api/patch/(\d+)/cancel", path)
            if match:
                return self._json(200, self.service.patch_cancel(match.group(1)))
            if path == "/api/patch":
                return self._json(200, self.service.patch_download(request))
            if path == "/api/hdr/jpeg":
                return self._json(200, self.service.hdr_jpeg(request))
            if path == "/api/settings/save":
                return self._json(200, self.service.settings_save(request))
            if path == "/api/settings/default":
                return self._json(200, self.service.save_default_settings(request))
            if path == "/api/settings/load":
                return self._json(200, self.service.settings.read(request.get("name")))
            if path == "/api/settings/list":
                return self._json(200, self.service.settings.list())
            if path == "/api/clair-obscur/refresh":
                return self._json(200, self.service.refresh_clair_obscur())
            if path == "/api/clair-obscur/editor":
                try:
                    return self._json(200, self.service.update_clair_editor(request))
                except (OSError, ValueError, csv.Error) as error:
                    return self._json(400, {"error": str(error)})
            return self._json(404, {"error": f"no route {path}"})
        except StaleRender as error:
            if self._client_gone(force=True):
                return
            return self._json(409, {"error": str(error), "stale": True})
        except moonlib.MoonlibError as error:
            # A cancellation caused by the peer closing is not a 400 to send to
            # that peer; there is no peer left.
            if self._client_gone(force=True):
                return
            return self._json(400, {"error": str(error)})
        except ConnectionError:
            # The response could not be written because the browser went away.
            return
        except Exception as error:  # pragma: no cover - surfaced to the page
            if self._client_gone(force=True):
                return
            traceback.print_exc()
            return self._json(500, {"error": f"{type(error).__name__}: {error}"})


def build_server(host: str, port: int, settings_dir: Optional[Path] = None) -> ThreadingHTTPServer:
    service = MoonService(settings_dir)
    print("opening terrain ...", flush=True)
    started = time.time()
    service.terrain()
    print(
        "terrain ready in %.1f s (%s)"
        % (
            time.time() - started,
            ", ".join(
                "%s %.0f m/px" % (p.name, km * 1000)
                for p, km in moonlib.global_dem_sources()
            )
            or "default pyramid",
        ),
        flush=True,
    )

    # Loaded here, in the one thread that exists before a single request is
    # served.  CSPICE keeps its pool in process-global state, so a load that
    # happened lazily inside the first request thread would race with the
    # others; doing it up front also turns a missing kernel into a line in the
    # banner instead of a 500 on the first render.
    started = time.time()
    session = moonlib.init_kernels()
    span = session.coverage_text()
    print(
        "kernels ready in %.1f s (%d files, %s%s)"
        % (
            time.time() - started,
            len(session.loaded),
            session.mode,
            "" if span is None else ", %s .. %s" % span,
        ),
        flush=True,
    )

    class Bound(Handler):
        pass

    Bound.service = service
    return ThreadingHTTPServer((host, port), Bound)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--settings-dir", type=Path, default=DEFAULT_SETTINGS_DIR,
                        help="directory of .conf files the settings panel lists")
    args = parser.parse_args(argv)

    httpd = build_server(args.host, args.port, args.settings_dir)
    host, port = httpd.server_address[:2]
    print(f"\n  moon web  ->  http://{host}:{port}/", flush=True)
    print(f"  settings  ->  {args.settings_dir}", flush=True)
    print("  Ctrl-C to stop\n", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
