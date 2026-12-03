"""Data-driven Clair-Obscur effect catalogue.

The built-in table is ``data/clair_obscur.csv``; a user table with the same
columns may sit beside it or anywhere the caller names.  This module only
reads and normalises the tables: the forecast engine and the page stay in
``events`` / ``web``.  Keeping the parser separate means the editable file can
be validated without starting a lunar render.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import package_data_dir

__all__ = [
    "CLAIR_OBSCUR_FILE",
    "ClairObscurSpec",
    "load_clair_obscur",
    "load_clair_obscur_file",
    "spec_key",
    "display_label",
]

CLAIR_OBSCUR_FILE = "clair_obscur.csv"
ORIGINAL_COLUMN = "原生事件标识"

#: The table's columns, in the order the reference workbook uses.  The last
#: four are free text and are not interpreted here.
COLUMNS = (
    "事件", "关键地貌", "类型", "晨昏线类型", "锚点纬度", "锚点经度",
    "余经度", "余经度误差", "起始太阳高度", "结束太阳高度",
    "最佳时刻太阳高度", "参考照片", "备注",
)


def spec_key(title: str) -> str:
    """Stable ASCII key for one row, independent of its position in the file."""
    folded = unicodedata.normalize("NFKD", str(title or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "_", folded.casefold()).strip("_")
    return slug or ("event_" + "_".join(f"{ord(ch):x}" for ch in folded.strip()))


def _number(value: Any) -> Optional[float]:
    text = str(value or "").strip().replace("°", "").replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    # ``nan`` and ``inf`` are not useful thresholds; treat them as absent.
    return number if number == number and abs(number) != float("inf") else None


def _direction(text: Any) -> Optional[str]:
    value = str(text or "").strip()
    if "日升" in value or "日出" in value:
        return "rise"
    if "日落" in value:
        return "set"
    return None


@dataclass(frozen=True)
class ClairObscurSpec:
    """One row of the editable Clair-Obscur table.

    Two shapes are accepted, matching the reference workbook:

    * an **anchored** row has ``lat``/``lon`` and a solar-altitude band;
    * a **colongitude-only** row has no anchor, and its window is written in
      the two solar-altitude columns while the best value is in 余经度.
    """

    key: str
    title: str
    source: str
    row: int
    feature: str = ""
    kind: str = ""
    direction: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    colong: Optional[float] = None
    colong_tolerance: Optional[float] = None
    alt_start: Optional[float] = None
    alt_end: Optional[float] = None
    alt_best: Optional[float] = None
    colong_start: Optional[float] = None
    colong_end: Optional[float] = None
    colong_best: Optional[float] = None
    reference: str = ""
    note: str = ""

    @property
    def anchored(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def colongitude_only(self) -> bool:
        return (not self.anchored and self.colong is not None
                and self.colong_start is not None
                and self.colong_end is not None)

    @property
    def incomplete(self) -> bool:
        if self.anchored:
            return (self.alt_start is None or self.alt_end is None
                    or self.alt_best is None)
        return not self.colongitude_only

    @property
    def sort_colongitude(self) -> Optional[float]:
        return self.colong

    @property
    def menu_label(self) -> str:
        return display_label(self)


def display_label(spec: ClairObscurSpec) -> str:
    """The page's menu text: ``余经度·事件名`` (or an em dash when absent)."""
    value = spec.sort_colongitude
    if value is None:
        prefix = "—"
    elif abs(value - round(value)) < 1e-9:
        prefix = f"{int(round(value))}°"
    else:
        prefix = f"{value:g}°"
    return f"{prefix}·{spec.title}"


def read_clair_rows(path: Path, *, strict: bool = False) -> List[Dict[str, str]]:
    """Read the editable values with their CSV spelling preserved."""
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [
                {column: str(row.get(column) or "") for column in (*COLUMNS, ORIGINAL_COLUMN)}
                for row in csv.DictReader(handle)
                if any(row.get(column) for column in (*COLUMNS, ORIGINAL_COLUMN))
            ]
    except (OSError, ValueError, csv.Error):
        if strict:
            raise
        return []


def clair_spec(row: Dict[str, str], *, source: str, row_number: int) -> Optional[ClairObscurSpec]:
    title = str(row.get("事件") or "").strip()
    if not title:
        return None
    lat = _number(row.get("锚点纬度"))
    lon = _number(row.get("锚点经度"))
    colong = _number(row.get("余经度"))
    tolerance = _number(row.get("余经度误差"))
    alt_start = _number(row.get("起始太阳高度"))
    alt_end = _number(row.get("结束太阳高度"))
    alt_best = _number(row.get("最佳时刻太阳高度"))
    direction = _direction(row.get("晨昏线类型"))
    if direction is None and alt_start is not None and alt_end is not None:
        direction = "set" if alt_start > alt_end else "rise"
    if alt_best is None and alt_start is not None and alt_end is not None:
        alt_best = 0.5 * (alt_start + alt_end)
    anchored = lat is not None and lon is not None
    colong_start = colong_end = colong_best = None
    if (not anchored and colong is not None
            and alt_start is not None and alt_end is not None):
        # Reference-file convention for colongitude-only rows.
        colong_start, colong_end, colong_best = (
            alt_start, alt_end, colong)
        alt_start = alt_end = alt_best = None
    return ClairObscurSpec(
        key=spec_key(title),
        title=title,
        source=source,
        row=row_number,
        feature=str(row.get("关键地貌") or "").strip(),
        kind=str(row.get("类型") or "").strip(),
        direction=direction,
        lat=lat,
        lon=lon,
        colong=colong,
        colong_tolerance=tolerance,
        alt_start=alt_start,
        alt_end=alt_end,
        alt_best=alt_best,
        colong_start=colong_start,
        colong_end=colong_end,
        colong_best=colong_best,
        reference=str(row.get("参考照片") or "").strip(),
        note=str(row.get("备注") or "").strip(),
    )


def clair_row_error(values: Dict[str, str], original: str = "") -> Optional[str]:
    """Validate an override or custom row against the forecast's CSV format."""
    if not values["事件"].strip():
        return "请输入事件名称"
    for column in COLUMNS[4:11]:
        if values[column].strip() and _number(values[column]) is None:
            return f"{column}必须为有限数值"
    direction = values["晨昏线类型"].strip()
    if direction and _direction(direction) is None:
        return "晨昏线类型须为日出或日落"
    lat, lon, colong, tolerance, start, end, best = (
        _number(values[column]) for column in COLUMNS[4:11])
    if (lat is None) != (lon is None):
        return "锚点纬度与经度须同时填写"
    if lat is None and original in ("lunar_x_v", "lunar_l"):
        return "配对事件须填写锚点纬度和经度"
    if colong is not None and not 0 <= colong <= 360:
        return "余经度须在 0° 至 360° 之间"
    if tolerance is not None and not 0 <= tolerance <= 180:
        return "余经度误差须在 0° 至 180° 之间"
    if start is None or end is None or start == end:
        return "请填写不同的起始和结束值"
    if lat is not None and lon is not None:
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return "锚点纬度或经度超出范围"
        if not all(-90 <= value <= 90 for value in (start, end)):
            return "太阳高度须在 −90° 至 90° 之间"
        if best is not None and not min(start, end) <= best <= max(start, end):
            return "最佳太阳高度须位于起始和结束值之间"
        if direction and (_direction(direction) == "rise") != (start < end):
            return "晨昏线类型与太阳高度变化方向不符"
    else:
        if colong is None or not all(0 <= value <= 360 for value in (start, end)):
            return "无锚点事件须填写余经度和 0° 至 360° 的起止值"
        span = (end - start) % 360
        if not span or (colong - start) % 360 > span:
            return "最佳余经度须位于起止范围内"
    return None


def clair_rows(builtin_path: Path, user_path: Path, *, strict: bool = False):
    """Merge original rows and editable values without losing invalid overrides."""
    originals = {}
    custom = {}
    for values in read_clair_rows(builtin_path, strict=strict):
        if values["事件"].strip():
            key = spec_key(values["事件"])
            originals[key] = {"original": key, "values": values, "edited": False}
    for index, values in enumerate(read_clair_rows(user_path, strict=strict)):
        original = values[ORIGINAL_COLUMN]
        title = values["事件"].strip()
        key = spec_key(title) if title else f"unnamed:{index}"
        if original != "custom" and (original or key) in originals:
            key = original or key
            originals[key] = {"original": key, "values": values, "edited": True}
        elif original == "custom" or title:
            custom[key] = {"original": "", "values": values, "edited": True}
    rows = [*originals.values(), *custom.values()]
    for row in rows:
        row["values"] = {column: row["values"][column] for column in COLUMNS}
        row["error"] = clair_row_error(row["values"], row["original"]) if row["edited"] else None
    return rows


def _read(path: Path, *, source: str) -> List[ClairObscurSpec]:
    return [
        spec for number, row in enumerate(read_clair_rows(path), start=2)
        if (spec := clair_spec(row, source=source, row_number=number)) is not None
    ]


def load_clair_obscur_file(path: Any) -> Tuple[ClairObscurSpec, ...]:
    """Read one table; missing or malformed rows are skipped, not fatal."""
    return tuple(_read(Path(path), source=Path(path).name))


def load_clair_obscur(
    user_path: Optional[Any] = None,
    *,
    builtin_path: Optional[Any] = None,
) -> Tuple[ClairObscurSpec, ...]:
    """Built-in table with an optional user table merged over it.

    A user row with the same visible title replaces the built-in row, so a
    reader can correct a condition without deleting the shipped line.  New
    titles are appended.  The result is sorted by the reference colongitude;
    rows without one go last, in title order.
    """
    builtin = Path(builtin_path) if builtin_path is not None else (
        package_data_dir() / CLAIR_OBSCUR_FILE)
    user = Path(user_path) if user_path is not None else None
    if user is None:
        specs = _read(builtin, source=builtin.name)
    else:
        specs = []
        for number, row in enumerate(clair_rows(builtin, user), start=2):
            if row["error"]:
                continue
            spec = clair_spec(row["values"], row_number=number,
                              source=user.name if row["edited"] else builtin.name)
            if spec is not None:
                specs.append(replace(spec, key=row["original"] or spec.key))
    return tuple(sorted(
        specs,
        key=lambda item: (
            item.sort_colongitude is None,
            item.sort_colongitude if item.sort_colongitude is not None else 0.0,
            item.title.casefold(),
        ),
    ))
