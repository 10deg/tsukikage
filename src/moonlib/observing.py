"""Low-Sun observing windows for lunar surface points."""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .errors import MoonlibError
from .frames import (direction_in_moon_frame, moon_elevation_deg,
                     moon_fixed_unit_vector, observer_position_moon_frame)
from .models import SurfaceFeature
from .numerics import bisect_root
from .observer import Observer
from .terrain import MOON_REFERENCE_RADIUS_KM
from .timeutil import as_time_range, to_utc


def observing_solar_altitudes(diameter_km: float) -> Tuple[float, float]:
    """Planning ranges for relief. Broad features benefit from a lower Sun."""
    if not math.isfinite(diameter_km) or diameter_km <= 0.0:
        raise MoonlibError("该地貌没有可用的直径。")
    if diameter_km < 20.0:
        return 5.0, 18.0
    if diameter_km < 80.0:
        return 3.0, 12.0
    return 2.0, 8.0


def _band_intervals(value_at, start: float, end: float, low: float, high: float,
                    step: float) -> List[Tuple[float, float]]:
    """Clip continuous intervals at both crossings and the query endpoints."""
    times = np.linspace(start, end, max(1, math.ceil((end - start) / step)) + 1)
    values = np.array([value_at(float(et)) for et in times])
    limits = {start, end}
    for threshold in (low, high):
        if not math.isfinite(threshold):
            continue
        residual = values - threshold
        limits.update(float(et) for et in times[residual == 0.0])
        crossings = np.flatnonzero(residual[:-1] * residual[1:] < 0.0)
        for i in crossings:
            limits.add(bisect_root(lambda et: value_at(et) - threshold,
                                   float(times[i]), float(times[i + 1]), tol=0.05))
    intervals = []
    edges = sorted(limits)
    for left, right in zip(edges, edges[1:]):
        if low <= value_at((left + right) * 0.5) <= high:
            if intervals and intervals[-1][1] == left:
                intervals[-1] = (intervals[-1][0], right)
            else:
                intervals.append((left, right))
    return intervals


def landform_windows(observer: Observer, feature: SurfaceFeature,
                     start: Any, end: Any) -> Dict[str, Any]:
    """Low-Sun windows while the Moon and the landform are both visible."""
    result = point_observing_windows(observer, feature.lat_deg, feature.lon_deg, start, end,
                                     diameter_km=feature.diameter_km)
    return {"feature": feature.to_dict(), **result}


def point_observing_windows(observer: Observer, lat_deg: float, lon_deg: float,
                            start: Any, end: Any, *,
                            diameter_km: Optional[float] = None) -> Dict[str, Any]:
    """Apply the same visibility and lighting criteria to any lunar point."""
    window = as_time_range((start, end))
    if window.end_et - window.start_et > 366 * 86400.0:
        raise MoonlibError("地貌观测窗口一次最多计算 366 天。")
    low, high = (3.0, 12.0) if diameter_km is None else observing_solar_altitudes(diameter_km)
    normal = moon_fixed_unit_vector(lat_deg, lon_deg)

    @lru_cache(maxsize=16384)
    def sun_altitude(et: float) -> float:
        cosine = float(np.dot(normal, direction_in_moon_frame("SUN", et)))
        return math.degrees(math.asin(max(-1.0, min(1.0, cosine))))

    def visibility(et: float) -> float:
        position = observer_position_moon_frame(et, observer)
        relative = position - MOON_REFERENCE_RADIUS_KM * normal
        facing = float(np.dot(normal, relative)) / float(np.linalg.norm(relative))
        return min(moon_elevation_deg(et, observer), math.degrees(facing))

    rows = []
    for left, right in _band_intervals(sun_altitude, window.start_et, window.end_et,
                                       low, high, 3600.0):
        direction = "rise" if sun_altitude(right) >= sun_altitude(left) else "set"
        for first, last in _band_intervals(visibility, left, right, 0.0, math.inf, 900.0):
            if last - first < 1.0:
                continue
            middle = (first + last) * 0.5
            rows.append({
                "start_utc": to_utc(first).isoformat(),
                "end_utc": to_utc(last).isoformat(),
                "when_utc": to_utc(middle).isoformat(),
                "direction": direction,
                "solar_altitude_deg": sun_altitude(middle),
                "altitude_deg": moon_elevation_deg(middle, observer),
            })
    return {"solar_altitudes_deg": [low, high], "items": rows}
