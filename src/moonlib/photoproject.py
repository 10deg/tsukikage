"""Shared MoonLabeler v2 calibration for map overlays and model textures."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Dict

import numpy as np

from .errors import MoonlibError
from .terrain import MOON_REFERENCE_RADIUS_KM, TerrainTile, srgb_to_linear


_MOON_COORDINATE_SYSTEM = {
    "body": "Moon",
    "frame": "MOON_ME",
    "latitude_type": "planetocentric",
    "longitude_direction": "east",
    "angle_unit": "degree",
    "reference_radius_km": 1737.4,
    "projection": "finite_distance_perspective",
    "pixel_origin": "top_left",
    "pixel_axes": ["right", "down"],
    "pixel_center_offset": [0.5, 0.5],
}


def _valid_vector(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return False
    try:
        numbers = [float(part) for part in value]
    except (TypeError, ValueError):
        return False
    return all(math.isfinite(part) for part in numbers)


def validate_project(project: Any) -> Dict[str, Any]:
    """Check the subset of a MoonLabeler v2 project required for photo projection."""
    if not isinstance(project, dict):
        raise MoonlibError("工程文件不是 JSON 对象")
    if project.get("format") != "MoonLabeler":
        raise MoonlibError("不是 MoonLabeler 工程")
    if type(project.get("version")) is not int or project["version"] != 2:
        raise MoonlibError("只支持 MoonLabeler 工程版本 2")
    coordinate = project.get("coordinate_system")
    if coordinate is not None:
        if not isinstance(coordinate, dict):
            raise MoonlibError("coordinate_system 无效")
        for key, expected in _MOON_COORDINATE_SYSTEM.items():
            if coordinate.get(key) != expected:
                raise MoonlibError(f"不支持的坐标约定：{key}")
    geometry = project.get("geometry")
    if not isinstance(geometry, dict):
        raise MoonlibError("照片尚未配准：geometry 为空")
    for key in ("observer", "right", "north", "sun"):
        if not _valid_vector(geometry.get(key)):
            raise MoonlibError(f"geometry.{key} 必须是三维单位向量")
    try:
        distance = float(geometry.get("distance_km"))
    except (TypeError, ValueError):
        raise MoonlibError("geometry.distance_km 无效")
    if not math.isfinite(distance) or distance <= MOON_REFERENCE_RADIUS_KM:
        raise MoonlibError("geometry.distance_km 必须大于月球半径")
    matrix = project.get("matrix")
    if not isinstance(matrix, list) or len(matrix) != 2:
        raise MoonlibError("matrix 必须是 2×3 矩阵")
    try:
        (a, b, tx), (c, d, ty) = ([float(part) for part in row] for row in matrix)
    except (TypeError, ValueError):
        raise MoonlibError("matrix 含非数值")
    if not all(math.isfinite(part) for part in (a, b, tx, c, d, ty)):
        raise MoonlibError("matrix 含非有限数值")
    if abs(a * d - b * c) < 1e-12:
        raise MoonlibError("matrix 不可逆")
    recognition = project.get("automatic_recognition") or {}
    if not isinstance(recognition, dict) or not isinstance(recognition.get("refinement") or {}, dict):
        raise MoonlibError("automatic_recognition 无效")
    surface = project.get("projection_surface")
    if surface is None:
        refinement = (project.get("automatic_recognition") or {}).get("refinement") or {}
        surface = "terrain" if refinement.get("relief_aware") is True else "sphere"
    if surface not in ("sphere", "terrain"):
        raise MoonlibError("projection_surface 必须是 sphere 或 terrain")
    size = project.get("image_size")
    if size is not None:
        if (not isinstance(size, (list, tuple)) or len(size) != 2
                or not all(isinstance(part, int) and part > 0 for part in size)):
            raise MoonlibError("image_size 必须是两个正整数")
    lens = (project.get("automatic_recognition") or {}).get("lens_distortion")
    if lens is not None:
        if not isinstance(lens, dict):
            raise MoonlibError("lens_distortion 无效")
        center = lens.get("center")
        try:
            center_values = [float(part) for part in center] if isinstance(
                center, (list, tuple)) and len(center) == 2 else None
            scale = float(lens.get("scale"))
            k = float(lens.get("k", 0.0))
        except (TypeError, ValueError):
            raise MoonlibError("lens_distortion 参数无效")
        if center_values is None or not all(math.isfinite(part) for part in center_values):
            raise MoonlibError("lens_distortion.center 无效")
        if not (math.isfinite(scale) and scale > 0 and math.isfinite(k) and 0 <= k <= 0.6):
            raise MoonlibError("lens_distortion 参数超出范围")
    return project


def sample_pixels(pixels: np.ndarray, y0: np.ndarray, x0: np.ndarray,
                  x1: np.ndarray, y1: np.ndarray,
                  fx: np.ndarray, fy: np.ndarray) -> np.ndarray:
    """Bilinear RGBA sample from a uint8 photo, returned as 0–1 floats.

    The photo cache is kept as bytes rather than float64: a 20-megapixel
    photograph is 80 MB of RGBA8 but 640 MB as float64, and the map usually has
    several open.  The interpolation happens here, per requested pixel, not on
    a full-frame copy.
    """
    top = (pixels[y0, x0].astype(np.float64) * (1.0 - fx)
           + pixels[y0, x1].astype(np.float64) * fx)
    bottom = (pixels[y1, x0].astype(np.float64) * (1.0 - fx)
              + pixels[y1, x1].astype(np.float64) * fx)
    return (top * (1.0 - fy) + bottom * fy) / 255.0


def project_points(project: Dict[str, Any], lon: np.ndarray,
                      lat: np.ndarray, height_km: np.ndarray):
    """Map selenographic points into a calibrated MoonLabeler image."""
    projection = _photo_projection(project, lon, lat, height_km)
    if projection is None:
        return None
    px, py, limb, width, height = projection
    valid = (limb > 0) & (px >= 0) & (px < width) & (py >= 0) & (py < height)
    return px, py, valid, width, height


def _photo_projection(project: Dict[str, Any], lon: np.ndarray,
                      lat: np.ndarray, height_km: np.ndarray):
    """Project to the photo and keep the signed distance test at the limb."""
    geometry = project.get("geometry") or {}
    matrix = project.get("matrix") or [[1, 0, 0], [0, 1, 0]]
    try:
        observer = [float(part) for part in geometry["observer"]]
        right = [float(part) for part in geometry["right"]]
        north = [float(part) for part in geometry["north"]]
        distance = float(geometry["distance_km"])
        (a, b, tx), (c, d, ty) = (
            [float(part) for part in row] for row in matrix)
    except (KeyError, TypeError, ValueError):
        return None
    lon_r = np.radians(lon)
    lat_r = np.radians(lat)
    surface = project.get("projection_surface")
    if surface is None:
        refinement = (project.get("automatic_recognition") or {}).get(
            "refinement") or {}
        surface = "terrain" if refinement.get("relief_aware") is True else "sphere"
    radius = 1.0 + (height_km / MOON_REFERENCE_RADIUS_KM if surface == "terrain" else 0.0)
    vx = radius * np.cos(lat_r) * np.cos(lon_r)
    vy = radius * np.cos(lat_r) * np.sin(lon_r)
    vz = radius * np.sin(lat_r)
    q = MOON_REFERENCE_RADIUS_KM / distance
    depth = vx * observer[0] + vy * observer[1] + vz * observer[2]
    denom = 1.0 - q * depth
    limb = np.where(denom > 1e-9, depth - q * (vx * vx + vy * vy + vz * vz), -1.0)
    safe = np.where(denom > 1e-9, denom, 1.0)
    u = (vx * right[0] + vy * right[1] + vz * right[2]) / safe
    w = -(vx * north[0] + vy * north[1] + vz * north[2]) / safe
    px = a * u + b * w + tx
    py = c * u + d * w + ty
    lens = (project.get("automatic_recognition") or {}).get("lens_distortion")
    if lens:
        try:
            center_x = float(lens["center"][0])
            center_y = float(lens["center"][1])
            scale = float(lens["scale"])
            k = float(lens.get("k", 0.0))
            dx = (px - center_x) / scale
            dy = (py - center_y) / scale
            factor = k * (dx * dx + dy * dy) * scale
            px = px + factor * dx
            py = py + factor * dy
        except (KeyError, TypeError, ValueError):
            return None
    size = project.get("image_size")
    try:
        image_w, image_h = int(size[0]), int(size[1])
    except (TypeError, ValueError, IndexError):
        return None
    return px, py, limb, image_w, image_h


def photo_footprint(project: Dict[str, Any]) -> tuple[np.ndarray, bool]:
    """Find reference-sphere points inside a calibrated photograph."""
    geometry = project["geometry"]
    axes = np.asarray([geometry[key] for key in ("observer", "right", "north")],
                      dtype=float)
    if not np.allclose(np.einsum("ik,jk->ij", axes, axes), np.eye(3), atol=1e-5):
        raise MoonlibError("配准配置的视角基准无效。")
    q = MOON_REFERENCE_RADIUS_KM / float(geometry["distance_km"])
    matrix = np.asarray(project["matrix"], dtype=float)
    width, height = project["image_size"]
    lens = (project.get("automatic_recognition") or {}).get("lens_distortion") or {}
    k = float(lens.get("k", 0.0))

    def surface(plane: np.ndarray) -> np.ndarray:
        # The perspective equation gives the nearer sphere intersection.
        squared = np.sum(plane * plane, axis=1)
        disc = 1.0 - (1.0 - q * q) * squared
        valid = disc >= 0
        depth = (q * squared[valid] + np.sqrt(disc[valid])) / (1.0 + q * q * squared[valid])
        side = (1.0 - q * depth[:, None]) * plane[valid]
        return np.einsum("ni,ij->nj", np.column_stack((depth, side[:, 0], -side[:, 1])), axes)

    x, y = np.meshgrid(np.linspace(0.0, width, 65), np.linspace(0.0, height, 65))
    pixels = np.column_stack((x.ravel(), y.ravel()))
    if k:
        center = np.asarray(lens["center"], dtype=float)
        delta = pixels - center
        cubic = k * np.sum((delta / float(lens["scale"])) ** 2, axis=1)
        low = np.zeros(len(delta))
        high = np.ones(len(delta))
        for _ in range(36):
            middle = (low + high) / 2.0
            below = middle + cubic * middle ** 3 < 1.0
            low = np.where(below, middle, low)
            high = np.where(below, high, middle)
        pixels = center + delta * ((low + high) / 2.0)[:, None]
    plane = np.einsum("ij,nj->ni", np.linalg.inv(matrix[:, :2]), pixels - matrix[:, 2])
    points = surface(plane)

    # The limb may fall entirely between image samples or inside all four
    # borders. Probe it directly so wide shots keep their full visible disk.
    theta = np.linspace(0.0, 2.0 * math.pi, 720, endpoint=False)
    radius = (1.0 - 1e-8) / math.sqrt(1.0 - q * q)
    limb = surface(radius * np.column_stack((np.cos(theta), np.sin(theta))))
    lon = np.degrees(np.arctan2(limb[:, 1], limb[:, 0]))
    lat = np.degrees(np.arcsin(np.clip(limb[:, 2], -1.0, 1.0)))
    _, _, in_photo, _, _ = project_points(project, lon, lat, np.zeros_like(lat))
    points = np.concatenate((points, limb[in_photo]))
    if len(points) < 3:
        raise MoonlibError("照片与月面没有可生成模型的覆盖范围。")
    return points, bool(np.all(in_photo))


def model_texture(project: Dict[str, Any], pixels: np.ndarray,
                  lon: np.ndarray, lat: np.ndarray, height_km: np.ndarray,
                  base: Any) -> tuple[np.ndarray, float]:
    """Sample the photo on the top mesh grid, with albedo outside coverage."""
    projection = project_points(project, lon, lat, height_km)
    if projection is None:
        raise MoonlibError("无法将照片投影到模型。")
    x, y, valid, width, height = projection
    if not np.any(valid):
        raise MoonlibError("这张照片没有覆盖所选地貌。")
    x, y = x[valid], y[valid]
    x0 = x.astype(np.intp)
    y0 = y.astype(np.intp)
    samples = sample_pixels(pixels, y0, x0, np.minimum(x0 + 1, width - 1),
                            np.minimum(y0 + 1, height - 1),
                            (x - x0)[:, None], (y - y0)[:, None])
    alpha = samples[:, 3:4]
    coverage = float(np.count_nonzero(alpha)) / valid.size
    if coverage == 0:
        raise MoonlibError("照片在所选地貌内的覆盖区域完全透明。")
    texture = (np.full((*valid.shape, 3), 0.52, dtype=np.float32)
               if base is None else np.array(base, dtype=np.float32, copy=True))
    texture[valid] = srgb_to_linear(samples[:, :3]) * alpha + texture[valid] * (1 - alpha)
    return texture, coverage


def _clip_top(points: np.ndarray, faces: np.ndarray,
              first_boundary: int) -> tuple[np.ndarray, np.ndarray]:
    """Cut indexed triangles at each signed boundary, welding shared cuts."""
    for boundary in range(first_boundary, points.shape[1]):
        signed = points[:, boundary]
        inside = signed[faces] >= 0.0
        count = np.count_nonzero(inside, axis=1)
        keep = faces[count == 3]
        crossing = (count == 1) | (count == 2)
        if not crossing.any():
            faces = keep
            continue

        one_in = count[crossing] == 1
        odd = np.argmax(inside[crossing] == one_in[:, None], axis=1)
        rotated = np.take_along_axis(
            faces[crossing], (odd[:, None] + np.arange(3)) % 3, axis=1)
        a, b, c = rotated.T
        edges = np.concatenate((np.column_stack((a, b)), np.column_stack((a, c))))
        unique, inverse = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True)
        start, end = unique.T
        cut = (signed[start] != 0.0) & (signed[end] != 0.0)
        cut_ids = np.where(signed[start] == 0.0, start, end)
        if cut.any():
            lo, hi = start[cut], end[cut]
            weight = signed[lo] / (signed[lo] - signed[hi])
            intersections = points[lo] + weight[:, None] * (points[hi] - points[lo])
            intersections[:, boundary] = 0.0
            cut_ids[cut] = np.arange(len(points), len(points) + len(lo))
            points = np.concatenate((points, intersections))

        ab, ac = cut_ids[inverse].reshape(2, -1)
        one_out = ~one_in
        faces = np.concatenate((
            keep,
            np.column_stack((a[one_in], ab[one_in], ac[one_in])),
            np.column_stack((ab[one_out], b[one_out], c[one_out])),
            np.column_stack((ab[one_out], c[one_out], ac[one_out])),
        ))
        x, y, z = faces.T
        faces = faces[(x != y) & (y != z) & (z != x)]
    used, reindexed = np.unique(faces.ravel(), return_inverse=True)
    return points[used], reindexed.reshape(-1, 3)


def clip_photo_tile(project: Dict[str, Any], pixels: np.ndarray, tile: TerrainTile,
                    lon: np.ndarray, lat: np.ndarray, height_km: np.ndarray) -> TerrainTile:
    """Keep the photographed terrain and close it along its new perimeter."""
    projection = _photo_projection(project, lon, lat, height_km)
    if projection is None:
        raise MoonlibError("无法将照片投影到模型。")
    px, py, limb, width, height = projection
    ny, nx = lon.shape
    bounds = np.stack((px, width - px, py, height - py, limb), axis=-1)
    if not np.isfinite(bounds).all():
        raise MoonlibError("配准配置无法生成有限的照片边界。")

    # Clamp the texture samples to the photo edge so the texels adjacent to a
    # cut never mix colour from terrain outside the photo.
    x = np.clip(px.ravel(), 0.0, width - 1)
    y = np.clip(py.ravel(), 0.0, height - 1)
    x0, y0 = x.astype(np.intp), y.astype(np.intp)
    rgba = sample_pixels(pixels, y0, x0, np.minimum(x0 + 1, width - 1),
                         np.minimum(y0 + 1, height - 1), (x - x0)[:, None],
                         (y - y0)[:, None]).reshape(ny, nx, 4)
    alpha = rgba[..., 3:]
    in_photo = np.all(bounds >= 0.0, axis=-1)
    covered_alpha = alpha[in_photo] if in_photo.any() else alpha
    coverage = float(np.count_nonzero(covered_alpha)) / covered_alpha.size
    if coverage == 0.0:
        raise MoonlibError("照片覆盖区域完全透明。")
    base = tile.texture if tile.texture is not None else 0.52
    texture = srgb_to_linear(rgba[..., :3]) * alpha + base * (1.0 - alpha)
    info = dict(tile.info, photo_coverage=coverage, photo_clipped=True, has_texture=True)
    if in_photo.all():
        return replace(tile, texture=texture, texture_grid_uv=True, info=info)

    u, v = np.meshgrid(np.linspace(0.0, 1.0, nx), np.linspace(1.0, 0.0, ny))
    points = np.column_stack((tile.vertices[:tile.top_count], u.ravel(), v.ravel(),
                              bounds.reshape(-1, 5)))
    top, faces = _clip_top(points, tile.faces[:tile.n_top_faces], 5)
    if not len(faces):
        raise MoonlibError("照片没有覆盖可生成模型的月面，请检查配准配置。")

    # A top edge used once is on the new perimeter. Duplicate the clipped top
    # at z=0 for the floor, which preserves concave edges and any holes.
    edges = np.concatenate((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]))
    size = len(top)
    keys = np.minimum(edges[:, 0], edges[:, 1]) * size + np.maximum(edges[:, 0], edges[:, 1])
    _, first, counts = np.unique(keys, return_index=True, return_counts=True)
    start, end = edges[first[counts == 1]].T
    sides = np.concatenate((np.column_stack((start, end + size, end)),
                            np.column_stack((start, start + size, end + size))))
    floor = faces[:, ::-1] + size
    vertices = top[:, :3].copy()
    # The old box can have a different centre than the clipped footprint.
    low = vertices.min(axis=0)
    high = vertices.max(axis=0)
    vertices[:, :2] -= (low[:2] + high[:2]) / 2
    bottom = vertices.copy()
    bottom[:, 2] = 0.0
    extent_mm = high[:2] - low[:2]
    scale = tile.info["scale_mm_per_km"]
    closed = np.concatenate((faces, sides, floor)).astype(np.int32)
    info.update(n_vertices=2 * size, n_faces=len(closed),
                long_side_mm=float(extent_mm.max()), short_side_mm=float(extent_mm.min()),
                width_km=float(extent_mm[0] / scale), height_km=float(extent_mm[1] / scale),
                model_height_mm=float(high[2]))
    return replace(tile, vertices=np.concatenate((vertices, bottom)).astype(np.float32),
                   faces=closed, texture=texture, top_count=size,
                   n_top_faces=len(faces), floor_face_count=len(floor),
                   top_uv=top[:, 3:5], info=info)
