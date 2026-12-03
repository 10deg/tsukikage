"""Names on a simulated Moon: which landforms are in frame, and where to write.

The simulator knows its own geometry exactly, so labelling is **projection, not
recognition**: every feature in the IAU gazetteer has a selenographic position,
every frame has a camera, and the pixel a named place lands on follows from the
two.  Nothing in this module looks at rendered pixels.

The projection is the inverse of the one the renderer raymarches with.  Pixel
``(i, j)`` of a frame is the ray

    direction ∝ forward + (i - (W-1)/2)·s·right + ((H-1)/2 - j)·s·up

so a surface point seen from the camera's own position lands back on the pixel
that ray came from.  Working through the camera *position* rather than treating
the view as orthographic is what keeps the outer third of the disk honest: at
45° from the sub-observer point the two differ by about a pixel on a 560 px
preview, and by several on a 3000 px export.

Two frames exist, because the page draws two kinds of picture:

``disk_frame``
    the whole Moon, orthographic along the observer direction, with the same
    ``disk_fraction`` and pixel scale :func:`moonlib.render_moon` used.
``region_frame``
    one telescope close-up: camera aimed at a selenographic target, rolled by
    the request's rotation, spanning the same ``span_km``.

Beyond position the planner decides *what is worth writing down*: a full-disk
preview has room for a few dozen names, so features are ranked by how big they
look, given a small bonus for the kinds that carry the most meaning per label
(maria, mountain ranges), and labels are pushed aside until they stop landing on
each other.  Text is measured with a character-class estimate rather than a font
(fonts are a presentation choice, and this module is a compute layer); the widths
are deliberately generous, because a page that leaves a little more air between
two labels looks right, while one that overlaps looks broken.
"""

from __future__ import annotations

import csv
import math
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Iterator, Set

import numpy as np

from .config import package_data_dir
from .outlines import line_parts, outline_for
from .errors import MoonlibError, TargetDataError
from .features import load_features, load_priority_features
from .instrument import ARCSEC_PER_RADIAN
from .models import MoonRenderSettings, MoonView, SurfaceFeature
from .observing import observing_solar_altitudes
from .moonview import _camera_basis, _rolled_basis, _target_vector
from .terrain import MOON_REFERENCE_RADIUS_KM, MoonTerrain

__all__ = [
    "NOMENCLATURE_FILE",
    "load_nomenclature",
    "load_chinese_names",
    "load_lunar100",
    "load_libration_targets",
    "marker_radius_px",
    "outline_exit_distance",
    "annotation_catalogue",
    "FrameProjection",
    "disk_frame",
    "region_frame",
    "rim_outline",
    "rim_anchor",
    "related_crater_names",
    "Annotation",
    "AnnotationPlan",
    "plan_annotations",
    "annotate_frame",
    "LANGUAGES",
    "FEATURE_CLASSES",
    "CLASS_LABELS",
    "BASIN_MIN_DIAMETER_KM",
    "canonical_kind",
    "feature_class",
]

#: Full IAU gazetteer for the Moon, rebuilt by ``tools/fetch_nomenclature.py``.
NOMENCLATURE_FILE = "lunar_nomenclature.csv"

#: Charles Wood's Lunar 100 observing list, transcribed from the published
#: table.  The file is data, not a build product: its rows are fixed by the
#: 2004 Sky & Telescope article and do not change when the IAU gazetteer does.
LUNAR100_FILE = "lunar100.csv"

#: A Lunar 100 entry with no published diameter (a ray system, a rille, a
#: region) is a point on the map, not a circle.  One kilometre keeps the
#: ``diameter_km`` contract positive without inventing a real extent; the
#: planner draws the marker and no rim.
LUNAR100_POINT_DIAMETER_KM = 1.0

#: The first entries of the Lunar 100 are about the Moon as a whole -- the
#: satellite, earthshine, the mare/highland dichotomy -- and have no point on
#: the surface to annotate.  They are kept in the data file with blank
#: coordinates and explained in the page's Lunar 100 tooltip.
LUNAR100_NO_POSITION = frozenset({1, 2, 3})

#: What a label may say: the official Chinese name, the IAU English one, or
#: both.  ``zh`` falls back to English for the few features that have no
#: translation rather than leaving them unnamed.
LANGUAGES = ("zh", "en", "both")

#: Kinds that earn a small label bonus *within their own family*.  Across
#: families the budget is shared round-robin instead, because a plain ranking by
#: apparent size gives a full-disk preview nothing but maria: they are the
#: largest things on the Moon by a wide margin, and there are twenty of them.
_KIND_BONUS = {
    "Mons": 8.0,
    "Vallis": 6.0,
    "Rima": 6.0,
    "Rupes": 5.0,
    "Dorsum": 4.0,
    "Catena": 4.0,
    "Promontorium": 4.0,
}

# ---------------------------------------------------------------------------
# classes: the families a reader sees, and can switch on and off
# ---------------------------------------------------------------------------
#: The categories a plan can be filtered by, in the order a page should show
#: them: biggest first, then the maria, then everything rarer than a crater.
#: ``basin`` and ``crater`` are size classes of the same IAU kind; the rest come
#: straight from the feature family the name and the gazetteer agree on.
FEATURE_CLASSES: Tuple[str, ...] = (
    # The order is the order the page's switches are drawn in, and a test
    # compares the two lists key by key.
    "basin",
    "mare",
    "crater",
    "lacus",
    "sinus",
    "palus",
    "rima",
    "vallis",
    "mons",
    "dorsum",
    "rupes",
    "catena",
    "promontorium",
    "albedo",
    "statio",
    "dome",
    "pit",
    "pyroclastic",
    "imp",
    "impact",
    "lunar100",
    "libration",
    "other",
)

#: Display names per class: ``(中文, English)``.  The Chinese names are the
#: categories of ``月面标记.xlsx`` -- the translation table's own sheet names --
#: with the one addition the table does not have, the size class that splits the
#: 环形坑 sheet into basins and craters.
CLASS_LABELS: Dict[str, Tuple[str, str]] = {
    "basin": ("大型撞击盆地", "Impact basin"),
    "mare": ("月海", "Mare"),
    "crater": ("环形坑", "Crater"),
    "lacus": ("月湖", "Lacus"),
    "sinus": ("月湾", "Sinus"),
    "palus": ("月沼", "Palus"),
    "rima": ("月溪", "Rima"),
    "vallis": ("月谷", "Vallis"),
    "mons": ("山脉", "Mons"),
    "dorsum": ("山脊", "Dorsum"),
    "rupes": ("峭壁", "Rupes"),
    "catena": ("坑链", "Catena"),
    "promontorium": ("海角", "Promontorium"),
    "statio": ("着陆点", "Statio"),
    "dome": ("穹丘", "Dome"),
    "pit": ("坑洞", "Lunar pit"),
    "pyroclastic": ("火成碎屑", "Pyroclastic"),
    "imp": ("不规则月海斑块", "Irregular mare patch"),
    "impact": ("撞击闪光", "NELIOTA impact"),
    "albedo": ("反照率特征", "Albedo feature"),
    "lunar100": ("Lunar 100", "The Lunar 100"),
    "libration": ("天平动目标", "Libration target"),
    "other": ("其他", "Other"),
}

#: Diameter at which a crater is called a basin.  The conventional floor in the
#: literature (Stuart-Alexander) is 300 km; below it a "basin" is just a large
#: crater, and above it a crater has the ring structure that makes one.
BASIN_MIN_DIAMETER_KM = 300.0

#: Which class a canonical kind belongs to.  ``Crater`` is split by size, so it
#: is absent here and handled in :func:`feature_class`.
_CLASS_BY_KIND = {
    # Crater used to be split by size here; the split is gone (see
    # feature_class) so it needs its own line.
    "Crater": "crater",
    "Mare": "mare",
    "Oceanus": "mare",
    "Lacus": "lacus",
    "Sinus": "sinus",
    "Palus": "palus",
    "Rima": "rima",
    "Vallis": "vallis",
    "Mons": "mons",
    "Dorsum": "dorsum",
    "Rupes": "rupes",
    "Catena": "catena",
    "Promontorium": "promontorium",
    "Statio": "statio",
    "Albedo Feature": "albedo",
    "Planitia": "mare",
    # The families the Virtual Moon Atlas keeps in tables of their own: without
    # these they all fell into 其他 and the class switches for them did nothing.
    "Basin": "basin",
    "Pit": "pit",
    "Pyroclastic": "pyroclastic",
    "IMP": "imp",
    "Irregular mare patch": "imp",
    "Rille": "rima",
    "Dome": "dome",
    "Impact": "impact",
    "Contemporary meteoritic impact": "impact",
    "Impact basin": "basin",
    "Historical site": "statio",
    "Lunar 100": "lunar100",
    "Libration target": "libration",
}

#: The first word of an IAU name *is* the feature family -- ``Mare Imbrium``,
#: ``Rimae Arzachel``, ``Montes Recti B``.  The gazetteer's own type column
#: disagrees for twenty near-side maria (the translation table files them under
#: 月海, a sheet the database builder did not know), so the name is what the
#: class is read from, with the type column as the fallback for the 8 700
#: craters that carry no such prefix.
_NAME_KINDS = {
    "mare": "Mare",
    "oceanus": "Oceanus",
    "lacus": "Lacus",
    "sinus": "Sinus",
    "palus": "Palus",
    "rima": "Rima",
    "rimae": "Rima",
    "vallis": "Vallis",
    "mons": "Mons",
    "montes": "Mons",
    "dorsum": "Dorsum",
    "dorsa": "Dorsum",
    "rupes": "Rupes",
    "catena": "Catena",
    "promontorium": "Promontorium",
    "statio": "Statio",
    "planitia": "Planitia",
    "pit": "Pit",
    "basin": "Basin",
}


#: A satellite feature: the name of its parent, a space, and one capital letter
#: ("Mons Bradley B", "Rima Hyginus A").  The letter names a *crater* on the
#: parent, whatever the parent is -- the IAU's own convention -- so the family a
#: satellite belongs to is the one its parent's family does not describe.
_SATELLITE_SUFFIX = re.compile(r"^.+\s[A-Z]$")


def canonical_kind(name_en: str, kind: str) -> str:
    """The kind a feature's own name implies, or the stored one.

    Only the first word is consulted, and only when it is a known descriptor and
    the row is not a lettered satellite: ``Montes Recti B`` is a 7 km crater on
    the range, not a mountain, and reading its first word as its family would
    have put it in 山脉 with a mountain's label bonus.  Everything else the rule
    touches is a repair -- the twenty near-side maria the shipped table files as
    ``Crater`` -- and no other row in the 9 048 disagrees with its own name.
    """
    name = str(name_en or "").strip()
    if str(kind or "") == "Basin":
        # The basin table is authoritative about basins: ``RUPES RECTA IMPACT
        # BASIN`` is a basin the atlas lists, even though its own name begins
        # with the word for a scarp.  Everything else is read from the name.
        return "Basin"
    if _SATELLITE_SUFFIX.match(name):
        return str(kind or "Feature")
    return _NAME_KINDS.get(name.split(" ")[0].casefold(), str(kind or "Feature"))


def feature_class(kind: str, diameter_km: float) -> str:
    """The category a page groups one feature under.

    ``kind`` must already be canonical (:func:`canonical_kind`), and the class
    comes from the kind alone.  A crater over 300 km used to be called a basin
    as well; the basins are now the ones the catalogue *names* as basins
    (``Impact basin`` rows from the Virtual Moon Atlas), so the size is no
    longer consulted -- two sources of truth for one word was one too many, and
    it put a hundred rings in 大型撞击盆地 that its own table does not list.
    """
    kind = str(kind or "Feature")
    return _CLASS_BY_KIND.get(kind, "other")

#: The families the label budget is split between, in the order the first round
#: of the round-robin takes them.
_FAMILY_ORDER = ("sites", "seas", "craters", "other")
_SEA_CLASSES = frozenset({"mare", "lacus", "sinus", "palus"})

#: The landing-site class.  Its *IAU* members are exempt from the label budget
#: *and* from the minimum-radius filter: every one of them in the frame is named
#: at every positive density.
#:
#: A landing site is a few kilometres across, so on a full disk it loses the
#: size ranking to every mare and every lettered crater; at the densities a
#: reader actually uses it was never named at all.  They are also the handful of
#: places on the Moon a reader is most likely to be looking for, and there are
#: only ten of them, so "all of them" is a bounded promise.
#:
#: The class also carries the atlas's **historical sites** -- Luna 2, Ranger 4,
#: the Apollo descent stages, the GRAIL twins, sixty-three of them -- which are
#: ``statio`` for the class switch and the colour but are *not* exempt: see
#: :func:`_family`.  Sixty-three extra always-on names would push every sea and
#: every mountain out of a thirty-label plan.
_SITE_CLASS = "statio"
#: The kind the IAU gives a landing site.
_SITE_KIND = "Statio"

#: Label weights.  Tier 0 is an overlay list that is always painted in full;
#: the ordinary layout gives higher tiers their captions before lower ones.
_LABEL_TIER0 = frozenset({"basin", "lunar100", "libration"})
_LABEL_TIER1 = frozenset({"mare"})
_LABEL_TIER2 = frozenset({
    "lacus", "sinus", "palus", "rima", "vallis", "mons", "dorsum",
    "rupes", "catena", "promontorium", "albedo",
})
#: The broad named tracts.  Once the density is above the default, these are
#: selected by area before any crater/line feature can take a slot.
_NAMED_REGION_GROUPS = frozenset({"mare", "lacus", "sinus", "palus"})
#: A crater this size is a major landmark, not an ordinary background crater.
_LARGE_CRATER_KM = 100.0
#: A lettered satellite this size is promoted to the ordinary-crater tier.
_LARGE_SATELLITE_KM = 30.0


def label_weight(feature: Any, group: Optional[str] = None) -> int:
    """The priority tier of one landform's caption (0 = always on top)."""
    group = group or feature_class(feature.kind, feature.diameter_km)
    if group in _LABEL_TIER0:
        return 0
    if group in _LABEL_TIER1:
        return 1
    if group in _LABEL_TIER2:
        return 2
    diameter = float(getattr(feature, "diameter_km", 0.0) or 0.0)
    if group == "crater":
        satellite = _satellite_letter(str(getattr(feature, "name_en", "")))
        if satellite:
            # Every main crater -- even the smallest -- outranks every
            # satellite.  The old shared tier let a large satellite outscore a
            # small parent, which is exactly the order the density slider
            # showed when a main crater vanished before its lettered companion.
            return 4 if diameter >= _LARGE_SATELLITE_KM else 5
        return 2 if diameter >= _LARGE_CRATER_KM else 3
    return 5


#: What a *landing site* is called, as opposed to the landmarks inside one.
#:
#: The IAU files both under ``Statio, stationes``: 静海基地 and 天河基地 are the
#: places spacecraft came down, while 南丘, 烟雾山 and 北辐射线 are the named
#: mountains, craters and rays *within* the Apollo sites -- seventy of them, all
#: filed the same way.  The sites are named for themselves (``Statio …``, and the
#: atlas's ``… APOLLO`` / ``TAURUS LITTROW VALLEY`` / ``ST GEORGE``); exempting
#: the whole class from the budget put forty traverse stations on a twelve-label
#: plan and pushed every sea out of it.
#:
#: ``APOLLO 11 BASE`` and the rest of the atlas's historical sites deliberately do
#: **not** match: they are places rather than landmarks, but there are sixty-three
#: of them, and exempting them would be the same mistake with a different
#: justification.
_SITE_NAME = re.compile(r"^Statio\b| APOLLO$|^TAURUS LITTROW VALLEY$|^ST GEORGE$",
                        re.IGNORECASE)


def is_landing_site(feature: Any) -> bool:
    """Whether this feature is a place something landed, not a landmark in one."""
    return (str(getattr(feature, "kind", "")) == _SITE_KIND
            and bool(_SITE_NAME.search(str(getattr(feature, "name_en", "")))))
#: A ceiling anyway, for a catalogue that grows one day.
_SITE_LIMIT = 40

#: Bonus for a feature in the curated showpiece catalogue.  Apparent size alone
#: is a poor guide to what a lunar observer wants named: Tycho is a sixth the
#: apparent radius of Clavius, and on a full disk it is the first thing anyone
#: looks for.  The showpieces are the project's own answer to "what is worth
#: pointing at", so they outrank an equally sized neighbour without outranking
#: something several times larger.
_HIGHLIGHT_BONUS = 22.0

#: A Lunar 100 target is a curated observing subject, so it outranks an
#: arbitrary neighbour of the same apparent size while that switch is on.  It
#: does not outrank the showpiece list (which is the project's own selection)
#: and it is not applied at all while the Lunar 100 class is off.
_LUNAR100_BONUS = 18.0
#: The hand-curated hidden priority list.  It is a class list rather than a
#: separate page category, so it gets a ranking bonus instead of a switch.
_PRIORITY_BONUS = 16.0

#: Marker discs are drawn this size regardless of a feature's real extent, and
#: the planner keeps labels off them; past a certain size a ray crater would
#: otherwise reserve a circle bigger than the label it is trying to place.
_MAX_MARKER_PX = 26.0

#: The font the layout constants above are quoted at.  Every length the planner
#: does not take from the frame is measured in label-heights, so that a plan for
#: the same frame at another font size is the *same plan*, scaled -- which is
#: what lets the page ask for one plan at the preview's size and another at
#: 10 000 px and show the same names in the same places.
_DEFAULT_FONT_PX = 13.0

#: Classes whose outline is worth drawing: the round ones.  A rille, a scarp or a
#: mountain chain has a diameter in the gazetteer too, but it is the length of
#: something that is not a circle, and drawing a circle round it would invent a
#: shape the Moon does not have.
_OUTLINE_CLASSES = frozenset({"basin", "crater", "mare", "lacus", "sinus", "palus",
                               "lunar100"})

#: Classes whose caption belongs **on** the formation instead of beside it.
#: These are the named tracts of the Moon -- the maria, lakes, bays and marshes
#: -- and a chart sets their names across the dark patch itself, not on a leader
#: pointing into it.  The planner still needs the beside-the-feature candidates
#: when the middle is taken by another caption, so this is a first choice, not
#: a rule.  The set is the IAU families a reader recognises as areas; craters,
#: mountains and rilles stay point features with a leader.
_REGION_CLASSES = frozenset({"mare", "lacus", "sinus", "palus"})

#: Classes whose marker may be recentred on the drawn rim.  Only the genuinely
#: round ones: a mare's gazetteer diameter is the width of an irregular patch,
#: and the centroid of a circle invented around it is not a better answer than
#: the catalogue's own centre.
_RIM_CENTRED_CLASSES = frozenset({"crater", "basin"})

#: Classes whose *height* is allowed to move the projected point.  Craters and
#: the traced linear features: a rille or a ridge is a small ground trace, so
#: its own height is the one the picture drew.  A mare's -- or a basin's --
#: level is an average over a very large, irregular patch, and standing the
#: single catalogue centre on that average made the point drift away from the
#: middle of the patch near the limb, so the large area classes keep the
#: historical reference-sphere projection.
_TERRAIN_LIFT_CLASSES = frozenset({
    "crater", "rima", "vallis", "mons", "dorsum", "rupes", "catena",
})

#: Linear families that may be labelled from a *visible part* of their outline
#: when the catalogue centre is outside the frame.  A rille or a mountain chain
#: is long; a close-up can hold half of it with its centre still off-picture.
_LINEAR_LABEL_CLASSES = frozenset({
    "rima", "vallis", "mons", "dorsum", "rupes", "catena",
})

#: The genuinely round impact features, used where a *rim* is meaningful
#: (recentring a marker on the drawn shape).  This is a separate question from
#: which classes get the centre-height lift above.
_ROUND_IMPACT_CLASSES = frozenset({"crater", "basin"})


# ---------------------------------------------------------------------------
# the catalogue
# ---------------------------------------------------------------------------
def load_nomenclature(path: Optional[Any] = None) -> Tuple[SurfaceFeature, ...]:
    """Read the full IAU gazetteer (or a user-supplied table of the same shape).

    Raises
    ------
    TargetDataError
        When the file is missing or a row cannot be parsed.  Rebuilding it is
        ``python tools/fetch_nomenclature.py``.
    """
    source = Path(path) if path is not None else package_data_dir() / NOMENCLATURE_FILE
    if not source.is_file():
        raise TargetDataError(
            f"Named-landform catalogue not found: {source}. Rebuild it with "
            "`python tools/fetch_nomenclature.py`."
        )
    return load_features(source)


def load_chinese_names(path: Optional[Any] = None) -> Dict[str, str]:
    """The official 中文名 the catalogue carries, keyed by its English name.

    Names live in the same file as the geometry, because they come from the same
    merge: ``tools/build_landform_db.py`` joins the IAU export to the official
    translation table, and a name with no feature (or a feature with no name) is
    reported there rather than guessed at here.
    """
    source = Path(path) if path is not None else package_data_dir() / NOMENCLATURE_FILE
    if not source.is_file():
        return {}
    names: Dict[str, str] = {}
    with source.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            name = (row.get("English Name") or "").strip()
            chinese = (row.get("名称") or "").strip()
            # The atlas tables carry an untranslated copy as its own Chinese
            # name (YANGEL -> YANGEL).  That is not a translation, and listing
            # it here only makes the "every key names a feature" guard fail.
            if name and chinese and chinese != name:
                names[name] = chinese
    return names


def load_lunar100(path: Optional[Any] = None) -> Tuple[SurfaceFeature, ...]:
    """Read the Lunar 100 observing list.

    The workbook the list came from is a table for a reader, not a machine:
    coordinates are strings such as ``18.9N`` / ``3.7W`` and a few sizes are
    ``—`` or ``N/A``.  The shipped ``lunar100.csv`` is the normalised form of
    that table: decimal signed degrees, a blank size where the list has none,
    and the list number kept as :attr:`SurfaceFeature.lunar100`.

    Rows with no coordinates are the first few entries about the Moon as a
    whole; they cannot be placed on a frame and are skipped.  A blank size
    becomes :data:`LUNAR100_POINT_DIAMETER_KM`, the point sentinel -- the
    annotation planner still draws the marker and simply has no rim to draw.
    """
    source = Path(path) if path is not None else package_data_dir() / LUNAR100_FILE
    if not source.is_file():
        raise TargetDataError(
            f"Lunar 100 list not found: {source}. It ships with the package; "
            "regenerate it from out/Lunar 100.xlsx."
        )
    features: List[SurfaceFeature] = []
    try:
        with source.open("r", encoding="utf-8", newline="") as handle:
            for row_number, row in enumerate(csv.DictReader(handle), start=2):
                try:
                    number = int(str(row.get("L") or "").strip())
                except ValueError:
                    continue
                name = (row.get("English Name") or "").strip()
                if not name:
                    continue
                lat_text = (row.get("Lat") or "").strip()
                lon_text = (row.get("Lon") or "").strip()
                if not lat_text or not lon_text:
                    continue
                try:
                    lat = float(lat_text)
                    lon = float(lon_text)
                    diameter = float((row.get("Diameter") or "").strip() or 0.0)
                except ValueError as exc:
                    raise TargetDataError(
                        f"{source.name} row {row_number}: cannot read "
                        f"Lat/Lon/Diameter for {name!r} ({exc})."
                    ) from exc
                if not (-90.0 <= lat <= 90.0):
                    raise TargetDataError(
                        f"{source.name} row {row_number}: latitude {lat} is off "
                        "the globe."
                    )
                significance = (row.get("Significance") or "").strip()
                if diameter <= 0.0:
                    diameter = LUNAR100_POINT_DIAMETER_KM
                chinese = (row.get("名称") or "").strip()
                features.append(
                    SurfaceFeature(
                        # The number is part of the name the reader sees: it is
                        # the key back to the published table, and keeping it in
                        # the name (rather than only in a side field) makes the
                        # label, the search box and the status line agree.
                        name_en=f"{number} {name}",
                        name_zh=(f"{number} {chinese}" if chinese else ""),
                        lat_deg=lat,
                        lon_deg=((lon + 180.0) % 360.0) - 180.0,
                        diameter_km=float(diameter),
                        kind="Lunar 100",
                        note=significance,
                        diameter_source="lunar100",
                        lunar100=number,
                        lunar100_significance=significance,
                    )
                )
    except OSError as exc:  # pragma: no cover - racing deletion
        raise TargetDataError(f"Cannot read {source}: {exc}") from exc
    return tuple(features)


def _name_key(name: str) -> str:
    """Fold a name for matching: accents, case and spacing do not count."""
    folded = unicodedata.normalize("NFKD", str(name or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return "".join(folded.casefold().split())


def _catalogue_name_key(name: str) -> str:
    """Fold a name for de-duplicating rows that differ only in punctuation.

    Unlike :func:`_name_key` this keeps the spaces: ``Mee S`` and ``Mees`` are
    different features, while ``Yangel'`` and ``YANGEL`` (the untranslated
    Virtual Moon Atlas copy of the same crater) are the same one.  A trailing
    apostrophe is the one punctuation the gazetteer uses inconsistently, and it
    is what made 扬格利 and 扬格利月溪 appear twice on the map.
    """
    folded = unicodedata.normalize("NFKD", str(name or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    for mark in ("'", "’", "`"):
        folded = folded.replace(mark, "")
    return " ".join(folded.casefold().split())


def load_libration_targets(path: Optional[Any] = None) -> Tuple[SurfaceFeature, ...]:
    """The packaged extreme-libration observing targets as map features.

    The limb-target catalogue is an independent list, like the Lunar 100: a
    target that also has an IAU name stays a separate row, because the list is
    what the reader is working through.  A target with no published radius is a
    point, using the same sentinel as a point-like Lunar 100 entry.
    """
    from .libration import load_targets

    features: List[SurfaceFeature] = []
    for index, target in enumerate(load_targets(path), start=1):
        # Like the Lunar 100, this is a numbered observing list; the prefix is
        # part of the name the reader sees and keeps a target distinct from the
        # gazetteer row for the same crater.
        prefix = f"LT{index}"
        diameter = 2.0 * float(target.radius_km)
        if diameter <= 0.0:
            diameter = LUNAR100_POINT_DIAMETER_KM
        note = " · ".join(
            part for part in (target.region, target.feature_type) if part
        )
        features.append(
            SurfaceFeature(
                name_en=f"{prefix} {target.english_name}",
                name_zh=f"{prefix} {target.name_zh or target.english_name}",
                lat_deg=float(target.lat_deg),
                lon_deg=float(target.lon_deg),
                diameter_km=float(diameter),
                kind="Libration target",
                note=note,
                diameter_source="libration",
            )
        )
    return tuple(features)


def annotation_catalogue(
    path: Optional[Any] = None,
    *,
    showpieces: Optional[Sequence[SurfaceFeature]] = None,
    lunar100_path: Optional[Any] = None,
) -> Tuple[SurfaceFeature, ...]:
    """Everything worth labelling: the gazetteer, with showpieces taking priority.

    The showpiece catalogue is merged in first so that its notes win over the
    gazetteer's bare English row for the same place, and so a small installation
    with only one of the two files still annotates something.  Showpiece kinds
    are folded onto the gazetteer's vocabulary ("Mountain" -> "Mons", "Rille" ->
    "Rima"), so that a caller filtering on ``kind`` gets the same meaning
    whichever file a name came from.

    Chinese names come from the database and **override** the showpiece
    catalogue's own translations, which were informal: the showpieces call
    Clavius 克拉维斯环形山, the official table calls it 克拉维斯, and the
    official name is the one the page should show.

    The Lunar 100 is appended as its own list, not merged with the gazetteer:
    a name the gazetteer also has (Clavius, Tycho, Mare Crisium) stays a
    separate Lunar 100 row, at the position and diameter the published list
    gives.  The list is a numbered observing sequence, so its entries must stay
    one-to-one with the table even where they name the same place twice.
    """
    primary = tuple(showpieces) if showpieces is not None else load_features()
    gazetteer = load_nomenclature(path)
    official = {
        _name_key(feature.name_en): feature.name_zh
        for feature in gazetteer
        if feature.name_zh
    }
    features: List[SurfaceFeature] = []
    showpiece_keys = set()
    #: Gentle key (spaces kept, apostrophes dropped) -> index in *features*.
    #: The IAU export and the Virtual Moon Atlas tables sometimes hold the same
    #: feature twice, once translated and once all-caps with no Chinese name;
    #: that is what made 扬格利 and 扬格利月溪 appear twice on the map.
    catalogue_keys: Dict[str, int] = {}
    for feature in primary:
        key = _name_key(feature.name_en)
        if key in showpiece_keys:
            continue
        showpiece_keys.add(key)
        translated = replace(feature, name_zh=official.get(key, feature.name_zh))
        catalogue_keys.setdefault(
            _catalogue_name_key(feature.name_en), len(features))
        features.append(_with_gazetteer_kind(translated))
    shown = {feature.name_en for feature in features}
    for feature in gazetteer:
        if feature.name_en in shown:
            continue
        if _name_key(feature.name_en) in showpiece_keys:
            # A showpiece already stands for this place under a name that folds
            # to the same key (Vallis Schröteri / Vallis Schroteri); its
            # informal Chinese name has just been replaced by the official one.
            continue
        gentle = _catalogue_name_key(feature.name_en)
        existing_index = catalogue_keys.get(gentle)
        if existing_index is not None:
            existing = features[existing_index]
            translated = bool(feature.name_zh) and feature.name_zh != feature.name_en
            untranslated = not existing.name_zh or existing.name_zh == existing.name_en
            if translated and untranslated:
                features[existing_index] = _with_gazetteer_kind(feature)
                shown.add(feature.name_en)
            continue
        # The gazetteer is otherwise *not* deduplicated against itself: folding
        # removes spaces, so a lettered crater collides with any base crater
        # whose name ends in that letter -- Mee S with Mees, Watt S with Watts --
        # and they are different features that both belong in the list.
        catalogue_keys[gentle] = len(features)
        shown.add(feature.name_en)
        features.append(_with_gazetteer_kind(feature))

    # The Lunar 100 is an independent observing list, not a set of aliases for
    # gazetteer rows: every list entry is its own feature, even when the name
    # or the place also appears above.  That is what the list *is* -- a second
    # catalogue the reader follows item by item -- and it keeps the numbering
    # and the published name intact.
    features.extend(load_lunar100(lunar100_path))
    features.extend(load_libration_targets())
    return tuple(features)


#: Showpiece-catalogue kinds that mean the same thing as a gazetteer category.
_KIND_SYNONYMS = {
    "Mountain": "Mons",
    "Valley": "Vallis",
    "Rille": "Rima",
    "Fault": "Rupes",
    "Ridge": "Dorsum",
    "Sea": "Mare",
}


def _with_gazetteer_kind(feature: SurfaceFeature) -> SurfaceFeature:
    """Fold a showpiece kind onto the gazetteer vocabulary, and repair the rest.

    The repair is not cosmetic: twenty near-side maria are filed as ``Crater``
    by the shipped table, which would put 雨海 in the crater class and give it a
    crater's outline rule.  The name decides.
    """
    synonym = _KIND_SYNONYMS.get(feature.kind, feature.kind)
    canonical = canonical_kind(feature.name_en, synonym)
    return feature if canonical == feature.kind else replace(feature, kind=canonical)


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------
def _unit(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    if norm < 1e-12:  # pragma: no cover - a zero camera axis is unusable
        raise MoonlibError("cannot build a frame from a zero-length axis.")
    return np.asarray(vector, dtype=np.float64) / norm


def surface_normals(lat_deg: Any, lon_deg: Any) -> np.ndarray:
    """Unit vectors of selenographic ``(lat, lon)`` points, in ``MOON_ME``."""
    lat = np.radians(np.asarray(lat_deg, dtype=np.float64))
    lon = np.radians(np.asarray(lon_deg, dtype=np.float64))
    cos_lat = np.cos(lat)
    return np.stack(
        (cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)), axis=-1
    )


@dataclass(frozen=True)
class FrameProjection:
    """The camera of one simulated frame, as a mapping to frame pixels.

    ``origin`` is the observer's position in the ``MOON_ME`` frame in km, and
    ``forward``/``right``/``up`` are the camera axes; ``pixel_scale`` is the
    tangent of the angle one pixel subtends, which is the same number the
    renderer's ray grid is built from.
    """

    kind: str
    width: int
    height: int
    origin: np.ndarray
    forward: np.ndarray
    right: np.ndarray
    up: np.ndarray
    pixel_scale: float
    sun: np.ndarray
    disk_fraction: Optional[float] = None
    span_km: Optional[float] = None
    rotation_deg: float = 0.0
    target_lon_deg: Optional[float] = None
    target_lat_deg: Optional[float] = None

    @property
    def arcsec_per_pixel(self) -> float:
        return self.pixel_scale * ARCSEC_PER_RADIAN

    def ground_sample_km(self, distance_km: float) -> float:
        """Surface kilometres per pixel at a given distance from the camera."""
        return self.pixel_scale * float(distance_km)

    def project(
        self, lat_deg: Any, lon_deg: Any, elevation_km: Any = 0.0
    ) -> Dict[str, np.ndarray]:
        """Frame pixels of selenographic points, plus what is true of each.

        Returns ``x``/``y`` in frame pixels, ``facing`` (the point is on the
        near side), ``incidence_deg`` (0 = directly under the Sun, 90 = on the
        terminator) and ``distance_km`` from the camera to the point.

        **Visibility is a hemisphere test, not a depth test.**  The Moon is a
        sphere, so the direction from the camera to a point on the *far* side
        still lies inside the disk's angular silhouette -- the near surface is
        simply in the way.  Testing the depth along the camera axis would
        therefore put every far-side feature "inside the frame", which is how a
        first version of this module ended up labelling 9 000 places at once.
        A point is visible when its surface normal faces the observer, and the
        far-side coordinates returned here are the projection continued through
        the Moon: callers must respect ``facing``.
        """
        normal = surface_normals(lat_deg, lon_deg)
        radius = MOON_REFERENCE_RADIUS_KM + np.asarray(elevation_km, dtype=np.float64)
        return self._project(normal, radius)

    def project_directions(
        self, directions: Any, elevation_km: Any = 0.0
    ) -> Dict[str, np.ndarray]:
        """Frame pixels of unit surface directions, on the reference sphere.

        The point of taking directions rather than lon/lat is :func:`rim_outline`,
        which walks a circle *on* the sphere: converting each sample back into
        coordinates would be a needless arc tangent, and would lose the pole.

        ``elevation_km`` is the one thing a direction cannot say on its own.  It
        keeps the direction as the surface *normal* and puts the point at the
        reference sphere plus the elevation, which is how a rim is drawn where
        the picture drew it: on the height field, not on the sphere under it.
        """
        return self._project(
            np.asarray(directions, dtype=np.float64),
            MOON_REFERENCE_RADIUS_KM + np.asarray(elevation_km, dtype=np.float64),
        )

    def _project(self, normal: np.ndarray, radius: Any) -> Dict[str, np.ndarray]:
        """Shared body of :meth:`project` and :meth:`project_directions`."""
        point = normal * np.asarray(radius)[..., None]
        offset = point - self.origin
        distance = np.linalg.norm(offset, axis=-1)
        direction = offset / np.maximum(distance, 1e-12)[..., None]
        # Contractions are written as einsum rather than ``@``: on macOS the
        # matrix-multiply ufunc routes through Accelerate, which leaves floating
        # point flags set and makes NumPy warn about overflow in a product whose
        # values are all near 1.0.
        depth = np.einsum("ij,j->i", direction, self.forward)
        facing = np.einsum("ij,j->i", normal, _unit(self.origin)) > 0.0
        safe = np.where(depth > 0.0, depth, 1.0)
        across = np.einsum("ij,j->i", direction, self.right) / safe
        along = np.einsum("ij,j->i", direction, self.up) / safe
        x = 0.5 * (self.width - 1) + across / self.pixel_scale
        y = 0.5 * (self.height - 1) - along / self.pixel_scale
        incidence = np.degrees(
            np.arccos(np.clip(np.einsum("ij,j->i", normal, self.sun), -1.0, 1.0))
        )
        return {
            "x": x,
            "y": y,
            "facing": facing,
            "incidence_deg": incidence,
            "distance_km": distance,
        }

    def apparent_radius_px(self, diameter_km: Any, distance_km: Any) -> np.ndarray:
        """Pixels the radius of a feature of *diameter_km* covers.

        The mean radius: a feature away from the sub-observer point is
        foreshortened into an ellipse, and this is the radius the label layout
        needs rather than the shape.
        """
        angular = 0.5 * np.asarray(diameter_km, dtype=np.float64) / np.maximum(
            np.asarray(distance_km, dtype=np.float64), 1e-9
        )
        return angular / self.pixel_scale

    def to_dict(self) -> Dict[str, Any]:
        """JSON-safe description, for a page that has to draw this frame."""
        return {
            "kind": self.kind,
            "width": int(self.width),
            "height": int(self.height),
            "pixel_scale": float(self.pixel_scale),
            "arcsec_per_pixel": self.arcsec_per_pixel,
            "disk_fraction": self.disk_fraction,
            "span_km": self.span_km,
            "rotation_deg": self.rotation_deg,
            "target_lon_deg": self.target_lon_deg,
            "target_lat_deg": self.target_lat_deg,
            "sun_direction": [float(v) for v in self.sun],
            "observer_position_km": [float(v) for v in self.origin],
        }


def disk_frame(
    view: MoonView,
    width: int,
    height: int,
    disk_fraction: Optional[float] = None,
) -> FrameProjection:
    """Frame of :func:`moonlib.render_moon` at a given preview size."""
    if disk_fraction is None:
        disk_fraction = MoonRenderSettings().disk_fraction
    if not 0.05 <= float(disk_fraction) <= 1.0:
        raise MoonlibError("disk_fraction must lie in [0.05, 1.0].")
    if int(width) < 8 or int(height) < 8:
        raise MoonlibError("a frame needs an image of at least 8x8 pixels.")
    forward, right, up = _camera_basis(view)
    pixel_scale = 2.0 * math.tan(
        math.radians(0.5 * view.angular_diameter_deg)
    ) / (float(disk_fraction) * min(int(width), int(height)))
    return FrameProjection(
        kind="disk",
        width=int(width),
        height=int(height),
        origin=float(view.distance_km) * np.asarray(view.observer_direction, dtype=np.float64),
        forward=forward,
        right=right,
        up=up,
        pixel_scale=pixel_scale,
        sun=_unit(np.asarray(view.sun_direction, dtype=np.float64)),
        disk_fraction=float(disk_fraction),
    )


@dataclass(frozen=True)
class GroundFrameProjection(FrameProjection):
    """Frame resampled onto the selection's local plane in kilometres."""

    ground: Optional[Dict[str, Any]] = None

    def _project(self, normal: np.ndarray, radius: Any) -> Dict[str, np.ndarray]:
        ground = self.ground
        if ground is None:
            return super()._project(normal, radius)
        x0, x1, y0, y1 = ground["bounds_km"]
        point = normal * ground["radius_km"]
        x = np.einsum("...i,i->...", point, ground["u"])
        y = np.einsum("...i,i->...", point, ground["v"])
        scale = ground["km_per_pixel"]
        facing = np.einsum("...i,i->...", normal, self.origin) > ground["radius_km"]
        facing &= np.einsum("...i,i->...", normal, ground["up"]) > 0
        if ground["ellipse"]:
            facing &= ((2 * x - x0 - x1) / (x1 - x0)) ** 2 + ((2 * y - y0 - y1) / (y1 - y0)) ** 2 <= 1
        return {
            "x": 0.5 * (self.width - 1) + (x - (x0 + x1) / 2) / scale,
            "y": 0.5 * (self.height - 1) - (y - (y0 + y1) / 2) / scale,
            "facing": facing,
            "incidence_deg": np.degrees(np.arccos(np.clip(
                np.einsum("...i,i->...", normal, self.sun), -1.0, 1.0))),
            "distance_km": np.linalg.norm(point - self.origin, axis=-1),
        }

    def apparent_radius_px(self, diameter_km: Any, distance_km: Any) -> np.ndarray:
        if self.ground is None:
            return super().apparent_radius_px(diameter_km, distance_km)
        return 0.5 * np.asarray(diameter_km) / self.ground["km_per_pixel"]


def region_frame(
    view: MoonView,
    lon_deg: float,
    lat_deg: float,
    span_km: float,
    width: int,
    height: int,
    rotation_deg: float = 0.0,
    terrain: Optional[MoonTerrain] = None,
    target_elevation_km: Optional[float] = None,
) -> FrameProjection:
    """Frame of :func:`moonlib.render_region` for the same arguments.

    *terrain* is used only to place the target on the height field, exactly as
    the renderer does.  *target_elevation_km* overrides that lookup: a caller
    that has the render's own :attr:`MoonRegion.target_elevation_km` should pass
    it, because the renderer may have cut a finer regional window than the
    terrain handed in here.  At a high-resolution close-up a kilometre of
    target-height difference tilts the camera by several pixels.
    """
    if int(width) < 8 or int(height) < 8:
        raise MoonlibError("a frame needs an image of at least 8x8 pixels.")
    if not float(span_km) > 0.0:
        raise MoonlibError("span_km must be positive.")
    origin = float(view.distance_km) * np.asarray(
        view.observer_direction, dtype=np.float64
    )
    if target_elevation_km is None:
        target = _target_vector(float(lon_deg), float(lat_deg), terrain)
    else:
        target = surface_normals(float(lat_deg), float(lon_deg)) * (
            MOON_REFERENCE_RADIUS_KM + float(target_elevation_km)
        )
    to_target = target - origin
    distance = float(np.linalg.norm(to_target))
    if distance <= 0.0:  # pragma: no cover - the observer is on the surface
        raise MoonlibError("the camera is at the target; no frame is defined.")
    forward = to_target / distance
    pole = np.array([0.0, 0.0, 1.0])
    up = pole - float(np.dot(pole, forward)) * forward
    up = _unit(up)
    right = _unit(np.cross(forward, up))
    right, up = _rolled_basis(right, up, float(rotation_deg))
    pixel_scale = 2.0 * math.tan(math.atan(0.5 * float(span_km) / distance)) / min(
        int(width), int(height)
    )
    return FrameProjection(
        kind="region",
        width=int(width),
        height=int(height),
        origin=origin,
        forward=forward,
        right=right,
        up=up,
        pixel_scale=pixel_scale,
        sun=_unit(np.asarray(view.sun_direction, dtype=np.float64)),
        span_km=float(span_km),
        rotation_deg=float(rotation_deg),
        target_lon_deg=float(lon_deg),
        target_lat_deg=float(lat_deg),
    )


# ---------------------------------------------------------------------------
# the height field a name is standing on
# ---------------------------------------------------------------------------
#: The Moon's relief, summit to basin floor, in kilometres: +10.8 km at the
#: Selenean summit and -9.1 km in the floor of Antoniadi, both of which the
#: survey this library renders has measured.  It is the one number needed to
#: bound how far a label can move when it is lifted off the reference sphere,
#: and it is stated once here rather than derived from a raster scan a plan
#: cannot afford.
_MOON_RELIEF_KM = 11.0


def _terrain_level(
    terrain: MoonTerrain, frame: FrameProjection, level: Optional[int] = None
) -> int:
    """Which DEM level a plan or a rim should read its elevations from.

    ``None`` means the level the renderer itself would choose for this frame's
    footprint -- :meth:`RasterPyramid.level_for_ground_scale` on the ground the
    frame covers per pixel.  (A render that supersamples reads one level finer
    still; the smoothing that leaves is a few hundredths of a pixel.)  That rule
    is what keeps a full-disk plan affordable: at a 600 px preview one pixel
    already spans nearly 6 km, so the level it reads is 7.6 km per pixel and the
    few thousand lookups touch 2 MB of raster.  The base level is 0.24 km per
    pixel and 2 GB of raster, and a scattered read of eight thousand points from
    it is a second of page faults for a correction no picture could show.  A
    caller that wants the finest field anyway passes the level explicitly, and a
    close-up (where the frame's own footprint is finer than the pyramid) reaches
    level 0 by itself.
    """
    if level is not None:
        return int(level)
    distance = float(np.linalg.norm(frame.origin))
    return terrain.dem.level_for_ground_scale(frame.ground_sample_km(distance))


def _mean_landform_height(
    terrain: MoonTerrain,
    lat_deg: float,
    lon_deg: float,
    diameter_km: float,
    level: int,
) -> float:
    """Average terrain height over a round feature's own footprint, km.

    The fallback for a feature whose rim cannot be walked because it crosses
    the limb.  The catalogue centre is one point on the ground; a large crater
    or basin has relief across its whole extent, and at the limb that relief is
    what shifts the picture of the feature away from the picture of its centre.
    Eight points on a ring plus the centre are enough to stand in for the
    feature without a per-pixel integral.
    """
    centre = surface_normals(lat_deg, lon_deg)
    east = np.cross(np.array([0.0, 0.0, 1.0]), centre)
    norm = float(np.linalg.norm(east))
    if norm < 1e-9:
        east = np.cross(np.array([0.0, 1.0, 0.0]), centre)
        norm = float(np.linalg.norm(east))
    east = east / max(norm, 1e-12)
    north = np.cross(centre, east)
    # Half the angular radius keeps the samples inside the feature; the cap
    # stops a hemisphere-sized basin from averaging the whole Moon.
    angular = min(
        math.radians(20.0),
        0.5 * max(float(diameter_km), 0.0) / MOON_REFERENCE_RADIUS_KM,
    )
    azimuth = np.linspace(0.0, 2.0 * math.pi, 8, endpoint=False)
    ring = (
        math.cos(angular) * centre[None, :]
        + math.sin(angular)
        * (
            np.cos(azimuth)[:, None] * east[None, :]
            + np.sin(azimuth)[:, None] * north[None, :]
        )
    )
    directions = np.vstack((centre[None, :], ring))
    latitudes = np.degrees(np.arcsin(np.clip(directions[:, 2], -1.0, 1.0)))
    longitudes = np.degrees(
        np.arctan2(directions[:, 1], directions[:, 0])
    )
    heights = np.asarray(
        terrain.height_km(longitudes, latitudes, level), dtype=np.float64
    )
    return float(np.mean(heights))


def _elevation_slack_px(frame: FrameProjection) -> float:
    """How far, in pixels, an elevation can move a point across the frame.

    This is what lets a plan sample the height field only where it matters.
    A point at radius ``c`` and angle ``theta`` from the camera axis lands
    ``c*sin(theta) / ((D + c*cos(theta)) * s)`` pixels from the frame centre
    (``D`` the camera distance, ``s`` the pixel scale), so lifting it by one
    kilometre moves it by ``D*sin(theta) / ((D + c*cos(theta))**2 * s)``.  On
    the near side ``cos(theta) > 0``, and the derivative is largest at the limb,
    where it is ``1/(D*s)``: the relief over one pixel's worth of distance.  A
    feature whose sphere pixel is inside the frame by less than this may still
    be in the picture once it is standing on the ground, and one further out
    than this cannot be.  The extra pixel covers the second-order term the
    derivative drops, and the coarse level's own smoothing of the ground.

    Frames of both kinds are covered: a close-up's ``D*s`` is the span of one
    pixel on the ground, so the slack there is metres of relief per pixel.
    """
    distance = float(np.linalg.norm(frame.origin))
    return _MOON_RELIEF_KM / max(distance * frame.pixel_scale, 1e-12) + 1.0


# ---------------------------------------------------------------------------
# what to label, and where to write it
# ---------------------------------------------------------------------------
def rim_outline(
    frame: FrameProjection,
    lat_deg: float,
    lon_deg: float,
    diameter_km: float,
    *,
    points: int = 48,
    terrain: Optional[MoonTerrain] = None,
    terrain_level: Optional[int] = None,
) -> Optional[Tuple[Tuple[float, float], ...]]:
    """Closed polygon of a feature's rim in frame pixels, or ``None``.

    The rim is walked as a **small circle on the sphere**: the centre direction
    is rotated by the feature's angular radius towards each of *points*
    azimuths, and every sample is projected through the frame's own camera.  On
    a sphere that is not a circle in the picture -- it opens into the ellipse
    foreshortening makes of it, and near the limb into a shape no ellipse
    describes -- which is exactly why the samples are projected instead of an
    ellipse being fitted.

    *terrain* moves the circle onto the height field: the direction of each
    sample is kept as the rim's own normal, and the sample is placed at the
    reference sphere plus the elevation there (see
    :meth:`FrameProjection.project_directions`).  A rim read off the sphere is
    drawn inside the limb the renderer draws by however high that ground
    happens to be -- a kilometre of relief is 0.16 px at 600 px and 0.65 px at
    2400 -- so a caller that has the terrain should say so.  *terrain_level*
    picks the DEM level, ``None`` for the one the frame's footprint asks for.

    Two things return ``None`` rather than a broken shape: a feature whose
    centre is on the far side, and one whose rim crosses the limb, where part of
    the circle is simply not there to draw.

    The outline is a *reference* outline: it says where the gazetteer puts the
    centre and how wide it says the feature is.  Irregular rims, flooded craters
    and basins whose walls have been buried are not circles, and this does not
    pretend to trace them.
    """
    center = surface_normals(lat_deg, lon_deg)
    if float(np.dot(center, _unit(frame.origin))) <= 0.0:
        return None
    if not diameter_km > 0.0 or points < 8:
        return None
    angular = 0.5 * float(diameter_km) / MOON_REFERENCE_RADIUS_KM
    # A local frame at the centre: east along the parallel, north along the
    # meridian.  At a pole the east direction is undefined, so it is taken from
    # the meridian instead -- any perpendicular will do, the circle is a circle.
    east = np.cross(np.array([0.0, 0.0, 1.0]), center)
    norm = float(np.linalg.norm(east))
    if norm < 1e-9:
        east = np.cross(np.array([0.0, 1.0, 0.0]), center)
        norm = float(np.linalg.norm(east))
    east = east / max(norm, 1e-12)
    north = np.cross(center, east)
    azimuth = np.linspace(0.0, 2.0 * math.pi, int(points), endpoint=False)
    directions = (
        math.cos(angular) * center[None, :]
        + math.sin(angular)
        * (
            np.cos(azimuth)[:, None] * east[None, :]
            + np.sin(azimuth)[:, None] * north[None, :]
        )
    )
    if terrain is None:
        projected = frame.project_directions(directions)
    else:
        # The circle above is a circle of *directions*; the ground along it is
        # what decides where each of those directions meets the surface.  The
        # samples go back to lon/lat only to be looked up, and the pole is no
        # trouble: the direction is the normal either way.
        level = _terrain_level(terrain, frame, terrain_level)
        heights = np.asarray(
            terrain.height_km(
                np.degrees(np.arctan2(directions[:, 1], directions[:, 0])),
                np.degrees(np.arcsin(np.clip(directions[:, 2], -1.0, 1.0))),
                level,
            ),
            dtype=np.float64,
        )
        projected = frame.project_directions(directions, heights)
    if not bool(np.all(projected["facing"])):
        return None
    xs = np.asarray(projected["x"], dtype=np.float64)
    ys = np.asarray(projected["y"], dtype=np.float64)
    if not (np.isfinite(xs).all() and np.isfinite(ys).all()):
        return None
    return tuple(
        (round(float(x), 1), round(float(y), 1)) for x, y in zip(xs, ys)
    )


def _polygon_centroid(
    points: Sequence[Tuple[float, float]]
) -> Optional[Tuple[float, float]]:
    """Area centroid of a closed polygon, or ``None`` when it has no area.

    Vertices are *not* equally spaced in the picture once a circle on the
    sphere is projected near the limb -- the far side of a rim is compressed
    into a few pixels -- so the mean of the vertices would bias the answer
    outwards.  The shoelace centroid weights each triangle by its own area,
    which is the projected shape's actual centre.
    """
    if len(points) < 3:
        return None
    twice_area = 0.0
    centre_x = 0.0
    centre_y = 0.0
    for (x1, y1), (x2, y2) in zip(points, list(points[1:]) + [points[0]]):
        cross = float(x1) * float(y2) - float(x2) * float(y1)
        twice_area += cross
        centre_x += (float(x1) + float(x2)) * cross
        centre_y += (float(y1) + float(y2)) * cross
    if abs(twice_area) < 1e-9:
        return None
    centroid = (
        centre_x / (3.0 * twice_area),
        centre_y / (3.0 * twice_area),
    )
    if not (math.isfinite(centroid[0]) and math.isfinite(centroid[1])):
        return None
    return centroid


def rim_anchor(
    frame: FrameProjection,
    lat_deg: float,
    lon_deg: float,
    diameter_km: float,
    *,
    points: int = 48,
    terrain: Optional[MoonTerrain] = None,
    terrain_level: Optional[int] = None,
) -> Optional[Tuple[float, float]]:
    """Where a round feature's *drawn* centre is, in frame pixels.

    The gazetteer gives a centre on the reference sphere, and the renderer puts
    the ground at its own height there.  For a feature seen face-on those are
    the same point in the picture.  Near the limb they are not: the rim is a
    three-dimensional circle stood on the height field, and its projection is
    compressed on the far side and stretched on the near side, so the pixel
    the catalogue centre projects to is not the middle of the shape the reader
    sees.

    This walks the same rim :func:`rim_outline` draws and returns the projected
    polygon's **area centroid** -- the visual centre of the feature -- so a
    marker can sit in the middle of the crater rather than on the ground point
    underneath its catalogue coordinates.  ``None`` when there is no complete
    rim to measure (far side, or a rim crossing the limb).
    """
    outline = rim_outline(
        frame,
        lat_deg,
        lon_deg,
        diameter_km,
        points=points,
        terrain=terrain,
        terrain_level=terrain_level,
    )
    if outline is None:
        return None
    return _polygon_centroid(outline)


@dataclass(frozen=True)
class Annotation:
    """One named feature inside a frame, with its marker and its label box."""

    name_en: str
    name_zh: str
    kind: str
    lat_deg: float
    lon_deg: float
    diameter_km: float
    x: float
    y: float
    radius_px: float
    incidence_deg: float
    illuminated: bool
    score: float
    label: str
    label_x: Optional[float]
    label_y: Optional[float]
    label_w: float
    label_h: float
    leader: bool
    outline: Optional[Tuple[Tuple[float, float], ...]] = None
    feature_class: str = "other"
    #: True when this item belongs to the selected crater's family -- the parent
    #: and its lettered satellites.  The page paints those with a halo; they may
    #: also be included without a caption when they would otherwise have lost
    #: their label to the budget.
    highlight: bool = False
    #: True when the caption is set *across its own formation* -- a mare's name
    #: on the mare, as a paper chart does it -- rather than beside it with a
    #: leader.  Such a caption covers its own marker and carries no leader line.
    region: bool = False
    #: The projected area ring or a legacy single path. Source polylines are
    #: in :attr:`outline_paths` and crater rims are in :attr:`outline`.
    outline_path: Optional[Tuple[Tuple[float, float], ...]] = None
    outline_closed: bool = False
    #: The path the *name* follows when that is not the painted outline: a
    #: mountain chain's interior centreline.  ``None`` means use
    #: :attr:`outline_path`, which is also what a rille or ridge does.
    text_path: Optional[Tuple[Tuple[float, float], ...]] = None
    #: True when the name's path runs from its western end to its eastern end.
    #: The page uses this instead of guessing from the projected tangent, so a
    #: dragged caption keeps one reading direction.
    text_forward: bool = True
    text_closed: bool = False
    #: Per-item type size in frame pixels.  Zero means "use the plan's size";
    #: crater captions carry their own so a main crater and its lettered
    #: satellite can differ by the reader's 字号强调 setting.
    font_px: float = 0.0
    #: Source line parts projected separately, including detached branches.
    outline_paths: Optional[Tuple[Tuple[Tuple[float, float], ...], ...]] = None

    @property
    def labelled(self) -> bool:
        return self.label_x is not None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name_en": self.name_en,
            "name_zh": self.name_zh,
            "kind": self.kind,
            "class": self.feature_class,
            "lat_deg": self.lat_deg,
            "lon_deg": self.lon_deg,
            "diameter_km": self.diameter_km,
            "x": round(self.x, 2),
            "y": round(self.y, 2),
            "radius_px": round(self.radius_px, 2),
            "incidence_deg": round(self.incidence_deg, 2),
            "illuminated": self.illuminated,
            "score": round(self.score, 3),
            "label": self.label,
            "labelled": self.labelled,
            "label_x": None if self.label_x is None else round(self.label_x, 2),
            "label_y": None if self.label_y is None else round(self.label_y, 2),
            "label_w": round(self.label_w, 2),
            "label_h": round(self.label_h, 2),
            "leader": self.leader,
            "highlight": bool(self.highlight),
            "region": bool(self.region),
            "outline": (
                None if self.outline is None
                else [[x, y] for x, y in self.outline]
            ),
            "outline_path": (
                None if self.outline_path is None
                else [[x, y] for x, y in self.outline_path]
            ),
            "outline_closed": bool(self.outline_closed),
            "outline_paths": (
                None if self.outline_paths is None
                else [[[x, y] for x, y in path] for path in self.outline_paths]
            ),
            "text_path": (
                None if self.text_path is None
                else [[x, y] for x, y in self.text_path]
            ),
            "text_forward": bool(self.text_forward),
            "text_closed": bool(self.text_closed),
            "font_px": round(float(self.font_px), 2) if self.font_px else 0.0,
        }


@dataclass(frozen=True)
class AnnotationPlan:
    """A frame's labels plus the counts that explain what was left out."""

    frame: FrameProjection
    items: Tuple[Annotation, ...]
    catalogue_size: int
    in_frame: int
    unlit: int
    too_small: int
    over_budget: int
    unplaced: int
    font_px: float
    language: str = "zh"
    #: The feature family the plan was asked to highlight, if any (the name as
    #: sent to :func:`plan_annotations`).  The page uses it to decide whether a
    #: new selection needs another request.
    related: Optional[str] = None
    terminator_targets: Tuple[Dict[str, Any], ...] = ()

    @property
    def labelled(self) -> int:
        return sum(1 for item in self.items if item.labelled)

    @property
    def outlined(self) -> int:
        return sum(1 for item in self.items if item.outline)

    def class_counts(self) -> Dict[str, int]:
        """How many placed items each class has, in :data:`FEATURE_CLASSES` order."""
        counts = {key: 0 for key in FEATURE_CLASSES}
        for item in self.items:
            counts[item.feature_class] = counts.get(item.feature_class, 0) + 1
        return counts

    def to_dict(self) -> Dict[str, Any]:
        return {
            "frame": self.frame.to_dict(),
            "items": [item.to_dict() for item in self.items],
            "font_px": self.font_px,
            "language": self.language,
            "related": self.related,
            "terminator_targets": list(self.terminator_targets),
            "counts": {
                "catalogue": self.catalogue_size,
                "in_frame": self.in_frame,
                "unlit": self.unlit,
                "too_small": self.too_small,
                "over_budget": self.over_budget,
                "placed": len(self.items),
                "labelled": self.labelled,
                "outlined": self.outlined,
                "unplaced": self.unplaced,
                "classes": self.class_counts(),
            },
        }


#: How wide a character is, in ems, by class.  Deliberately generous: the label
#: boxes only have to be big enough that text does not collide, and an estimate
#: that is a little too wide costs a little air, while one that is too narrow
#: lets two labels overlap.
_CHAR_WIDTH = {"wide": 1.0, "digit": 0.58, "upper": 0.68, "lower": 0.55, "thin": 0.34}


def estimate_text_width(text: str, font_px: float) -> float:
    """Width of *text* in pixels at *font_px*, without a font file.

    Characters are classified rather than measured: CJK and full-width
    punctuation take a full em, digits and capitals a bit more than half, and
    the thin punctuation in a name like ``"Vallis Schröteri"`` a third.
    """
    total = 0.0
    for character in str(text):
        code = ord(character)
        if code < 0x20:
            continue
        if code >= 0x1100 and (
            code <= 0x115F
            or 0x2E80 <= code <= 0xA4CF
            or 0xAC00 <= code <= 0xD7A3
            or 0xF900 <= code <= 0xFAFF
            or 0xFE30 <= code <= 0xFE6F
            or 0xFF00 <= code <= 0xFF60
            or 0xFFE0 <= code <= 0xFFE6
        ):
            total += _CHAR_WIDTH["wide"]
        elif character.isdigit():
            total += _CHAR_WIDTH["digit"]
        elif character.isupper():
            total += _CHAR_WIDTH["upper"]
        elif character in " .,:;'\"|!i l":
            total += _CHAR_WIDTH["thin"]
        else:
            total += _CHAR_WIDTH["lower"]
    return total * float(font_px)


#: LPND writes a plain crater as "…坑" and a satellite as "…坑A"; the page
#: prints just "…" and "… A".  The class word is already in the category colour
#: and switch, so repeating it on every caption is noise -- and on a dense frame
#: it is a character of width that could have been a second name.
_CRATER_WORD_SUFFIX = re.compile(r"坑\s*([A-Z])?\s*$")


def _crater_caption(text: str) -> str:
    """Drop the trailing 坑, turning "阿贝坑H" into "阿贝 H"."""
    if not text:
        return text
    match = _CRATER_WORD_SUFFIX.search(text)
    if not match:
        return text
    letter = match.group(1)
    base = text[: match.start()].rstrip()
    return f"{base} {letter}" if letter else base


def _satellite_letter(name_en: str) -> Optional[str]:
    match = re.search(r"\s([A-Z])$", str(name_en or "").strip())
    return match.group(1) if match else None


def related_crater_names(
    features: Sequence[SurfaceFeature], name: str
) -> Tuple[str, ...]:
    """The parent and lettered satellites that belong with one crater.

    The IAU names a satellite crater by putting a single capital after its
    parent's name -- ``Abbe B`` is a crater on ``Abbe`` -- so the family is a
    prefix question, not a table lookup.  Selecting either the parent or one of
    its letters therefore speaks about the whole family.

    Only round impact features take part.  A lettered crater on a mare is still
    a crater, but the mare itself is not a member of the family this returns:
    the request is about the crater and its satellites, and painting a whole sea
    as "related" would highlight a feature the reader did not ask about.
    """
    wanted = str(name or "").strip()
    if not wanted:
        return ()
    by_name = {feature.name_en: feature for feature in features}
    target = by_name.get(wanted)
    if target is None:
        return ()
    if feature_class(target.kind, target.diameter_km) not in _ROUND_IMPACT_CLASSES:
        return ()
    letter = _satellite_letter(wanted)
    parent_name = wanted.rsplit(" ", 1)[0] if letter else wanted
    family: List[str] = [wanted]
    parent = by_name.get(parent_name)
    if (
        parent is not None
        and parent.name_en != wanted
        and feature_class(parent.kind, parent.diameter_km) in _ROUND_IMPACT_CLASSES
    ):
        family.append(parent.name_en)
    prefix = parent_name + " "
    for feature in features:
        candidate = feature.name_en
        if candidate == wanted or not candidate.startswith(prefix):
            continue
        suffix = candidate[len(prefix):]
        if len(suffix) == 1 and suffix.isupper():
            if feature_class(feature.kind, feature.diameter_km) in _ROUND_IMPACT_CLASSES:
                family.append(candidate)
    # Preserve order while removing duplicates (a parent and a satellite can
    # both name the same row only if the catalogue is malformed).
    return tuple(dict.fromkeys(family))


def _display_label(feature: SurfaceFeature, language: str,
                   satellite: str = "full",
                   crater_suffix: bool = False) -> str:
    """What the page writes for one feature, in the language it asked for.

    ``zh`` falls back to English rather than drawing nothing: the official
    table covers 98.7% of the gazetteer, and an unnamed crater in a labelled
    picture reads as a bug.  ``both`` puts the official name first, which is
    the one a Chinese-language page is read for.

    *satellite* is the page's A/a switch: ``"full"`` keeps the parent name and
    the letter, ``"letter"`` writes only the letter.  It applies to lettered
    satellite craters, which are the only features that have one.

    *crater_suffix* is the 环形坑仅显示名字 switch, inverted: ``True`` puts
    the 坑 back on every crater, including lettered satellites and the crater
    targets of the libration list.  ``False`` keeps the bare name.
    """
    chinese, english = feature.name_zh, feature.name_en
    number = int(feature.lunar100 or 0)
    # The Lunar 100 is an English observing list; its numbers and names are the
    # published table's, so it is never translated on the picture even when the
    # rest of the catalogue is.
    feature_kind = feature_class(feature.kind, feature.diameter_km)
    if feature_kind == "lunar100":
        chinese = ""
    # The Lunar 100 names already carry their list number.  In the "both" form
    # the number belongs to the caption once, not twice.
    if not number:
        letter = _satellite_letter(english)
        if satellite == "letter" and letter:
            return letter
    craterish = feature_kind == "crater"
    if feature_kind == "libration" and chinese:
        note = str(feature.note or "")
        craterish = note.rstrip().lower().endswith("crater")
    if craterish and chinese:
        chinese = _crater_caption(chinese)
        if crater_suffix and language != "en":
            chinese = f"{chinese}坑"
    if language == "en" or not chinese:
        return english
    if language == "zh":
        return chinese
    if number:
        prefix = f"{number} "
        if english.startswith(prefix):
            english = english[len(prefix):]
    return f"{chinese}·{english}"


def _size_score(radius_px: float, unit: float = 1.0) -> float:
    """How much a feature's apparent size counts towards its label.

    Compressed logarithmically: Mare Imbrium is eleven times the apparent radius
    of Clavius, but it is not eleven times more worth naming, and a linear score
    would make the label budget a list of the same few maria every time.

    *unit* is the label-height scale (see :data:`_DEFAULT_FONT_PX`): the
    reference radius is twelve pixels *at the default font*, so the ranking of a
    frame does not depend on how many pixels it happens to be rendered at.
    """
    return 40.0 * math.log1p(max(float(radius_px), 0.0) / (12.0 * float(unit)))


def _family(kind: str, group: str = "") -> str:
    """Which share of the label budget a kind is drawn from.

    A few families rather than one per class: fifteen classes sharing a
    thirty-label budget would give a landing site the same number of names as
    the maria, and the round-robin exists to stop the *largest* things taking
    every slot, not to make every class equally loud.  Landing sites get their
    own family so that they can be drawn *first* -- see ``_SITE_SHARE``.
    """
    group = group or _CLASS_BY_KIND.get(kind, "")
    # Only the IAU's own landing sites get the sites family, and that family is
    # outside the budget.  The atlas's *historical* sites -- Luna 2, Ranger 4 and
    # the rest of the probes that hit the Moon -- are `statio` by class but they
    # are seventy of them, and exempting those emptied every other family out of
    # the plan.
    if kind == _SITE_KIND:
        return "sites"
    if group in _SEA_CLASSES:
        return "seas"
    if kind == "Crater":
        return "craters"
    return "other"


def _select_by_family(
    candidates: Sequence[Tuple[float, int, str]], budget: int
) -> Tuple[List[Tuple[float, int, str]], int]:
    """Take the best of each family in turn until *budget* labels are chosen.

    Returns the chosen ``(score, index, family)`` triples, best first within
    each family, and how many candidates were left over.
    """
    buckets: Dict[str, List[Tuple[float, int, str]]] = {}
    for item in candidates:
        buckets.setdefault(item[2], []).append(item)
    chosen: List[Tuple[float, int, str]] = []
    # Every landing site, before the budget is spent and outside it: they are the
    # smallest things here and the ones a reader is most likely to be looking
    # for, and the round-robin below would never reach them at a low density.
    sites = buckets.get("sites")
    while sites and len(chosen) < _SITE_LIMIT:
        chosen.append(sites.pop(0))
    while len(chosen) < budget:
        progressed = False
        for family in _FAMILY_ORDER:
            bucket = buckets.get(family)
            if bucket and len(chosen) < budget:
                chosen.append(bucket.pop(0))
                progressed = True
        if not progressed:
            break
    left_over = sum(len(bucket) for bucket in buckets.values())
    return chosen, left_over


def plan_annotations(
    frame: FrameProjection,
    features: Sequence[SurfaceFeature],
    *,
    max_labels: int = 30,
    min_radius_px: float = 2.5,
    min_diameter_km: float = 0.0,
    only_illuminated: bool = True,
    kinds: Optional[Iterable[str]] = None,
    classes: Optional[Iterable[str]] = None,
    font_px: float = 13.0,
    crater_emphasis: float = 1.5,
    crater_reserve: int = 0,
    padding_px: Optional[float] = None,
    margin_px: Optional[float] = None,
    elevation_km: float = 0.0,
    terrain: Optional[MoonTerrain] = None,
    terrain_level: Optional[int] = None,
    highlight: Optional[Iterable[str]] = None,
    language: str = "zh",
    outline_min_radius_px: float = 9.0,
    outline_points: int = 48,
    center_on_rim: bool = False,
    satellite: str = "full",
    satellites: bool = True,
    crater_suffix: bool = False,
    avoid_overlap: bool = True,
    focus: Optional[Dict[str, float]] = None,
    related: Optional[str] = None,
    lunar100: bool = False,
    terminator_diameters: Optional[Tuple[float, float]] = None,
    region: bool = False,
    obstacles: Optional[Sequence[Tuple[float, float, float, float]]] = None,
    preferred: Optional[Dict[str, Tuple[float, float]]] = None,
) -> AnnotationPlan:
    """Choose the labels for one frame and lay them out.

    Parameters
    ----------
    frame
        Camera of the frame being annotated.
    features
        Catalogue to choose from; usually :func:`annotation_catalogue`.
    max_labels
        Label budget. Zero hides all automatic labels and markers. An explicit
        related-crater selection may still contribute highlight markers.
    min_radius_px
        Smallest apparent radius worth a marker, so a close-up of a mare floor
        does not fill up with the gazetteer's lettered craterlets.
    min_diameter_km
        Hard floor on published diameter, for callers that want a short list.
    only_illuminated
        Drop features on the night side of the terminator.
    kinds
        Restrict to these kinds (``{"Crater", "Mare", …}``); ``None`` keeps all.
    classes
        Restrict to these classes (:data:`FEATURE_CLASSES`); ``None`` keeps all.
        This is the filter a page puts a switch on, because it is the grouping a
        reader recognises: 大型撞击盆地, 月海, 月溪, …
    font_px
        Font size the layout assumes the page will draw with.  Returned in the
        plan so the two cannot disagree.
    crater_emphasis
        Difference in points between a main crater's caption and its lettered
        satellite's.  Positive makes the parent larger; the pair is centred on
        *font_px*.  Per-item sizes travel in the plan, so the painter and the
        layout cannot disagree.
    crater_reserve
        Experimental: keep this many main (unlettered) crater captions even
        when the ordinary budget would spend the slots on the broad maria.
        Zero is the shipped default; the preview tool uses it to compare a
        more map-like full-disk plan without changing the page.
    elevation_km
        Height above the reference sphere to place *every* feature at, used
        only when *terrain* is ``None``: it is the historical single scalar the
        whole catalogue shares.
    terrain
        Height field to place the features on.  With it, each feature is
        projected at the elevation of the ground under it, which is where the
        renderer drew it -- reading the elevations off the reference sphere
        instead leaves a label on the sphere, up to two pixels from its own
        ground at 600 px and seven at 2400 -- and *elevation_km* is then not
        used.  ``None`` (the default) keeps the plan on the reference sphere, to
        the last bit of what it was before this parameter existed.
    terrain_level
        DEM level the elevations are read from; ``None`` asks
        :func:`_terrain_level` for the one this frame's footprint is drawn at,
        which is the cheap one to read as well.
    highlight
        Names to treat as showpieces (:data:`_HIGHLIGHT_BONUS`).  Matching
        ignores accents, case and spacing; see :func:`annotate_frame`.
    language
        One of :data:`LANGUAGES`.  The label text decides the layout, so this is
        a layout input, not a display detail: 克拉维斯 and Clavius are different
        widths, and a plan laid out for one is the wrong plan for the other.
    outline_min_radius_px
        Apparent radius at which a round feature also gets its rim drawn.  Below
        it the outline would be smaller than the marker it surrounds.
    outline_points
        Samples around one rim; 48 is smooth at any zoom the page offers.
    center_on_rim
        Put a round feature's marker on the **visual centre of its drawn rim**
        instead of on the pixel its catalogue coordinates project to.  The two
        agree on a sphere; on the height field near the limb the rim is a
        three-dimensional circle and its projection is no longer centred on
        that pixel.  Off by default, because most callers arrived before the
        height field did and the historical pixel is their contract; the web
        page asks for it.
    satellite
        ``"full"`` writes a satellite crater's parent and letter (``阿贝 B``);
        ``"letter"`` writes only the letter (``B``).
    satellites
        When false, lettered satellite craters (``阿贝 B``, ``Abbe B``) are left
        out of the plan entirely.  ``satellite`` then only decides how the
        remaining ones would be written; the two switches are independent.
    crater_suffix
        ``True`` writes the 坑 back on every crater -- ``哥白尼坑``,
        ``哥白尼 A坑`` -- and on the crater targets in the libration list.
        ``False`` is the bare name the page has always drawn.
    avoid_overlap
        When false, every chosen name gets its nearest slot without testing it
        against the others.  The result may overlap, which is what the highest
        densities need; the default keeps the collision-free layout.
    focus
        Optional box in sky space -- ``lon_deg``, ``lat_deg``, ``radius_deg``,
        ``aspect``, ``rotation_deg`` -- that gets a finer size floor and a
        second label budget.  This is 针对选框标注: the rest of the frame keeps
        its normal density.
    related
        Name of the crater whose family the page has selected.  The parent and
        its lettered satellites are marked ``highlight``; any that would have
        lost their caption to the budget are still returned as markers (without
        a caption), so the selection can show the whole family at once.  This
        does not change which *other* names are chosen or where they are placed.
    lunar100
        Show Charles Wood's Lunar 100 as an additional classification.  It is
        **opt-in**: ``classes=None`` still means the ordinary geological
        families, and this flag is what the page's Lunar 100 switch sends.  With
        it on, tagged existing places are painted in the Lunar 100 colour and
        the list's descriptive names are added; every locatable list entry also
        gets a marker even when the label budget is smaller than 97.
    terminator_diameters
        Optional inclusive diameter bounds in km. Relief features within their
        low-Sun observing bands get first claim on the label budget.
    region
        Set the names of the named **tracts** -- the maria, lakes, bays and
        marshes of :data:`_REGION_CLASSES` -- across the formation itself
        instead of beside it: the caption is centred on the feature's own
        position and carries no leader, the way a chart writes a sea's name on
        the sea.  Other families keep their beside-the-feature captions.
    obstacles
        Rectangles in frame pixels -- ``(x, y, width, height)`` -- that are
        already on the picture and must stay legible: a legend, an inset, a
        scale bar.  Captions and their leaders are laid out around them.  The
        rectangles are only obstacles; they are not labels, so they never take a
        name's slot.
    preferred
        Optional ``{feature name: (dx, dy)}`` hints from the previous frame of
        an animation.  A caption whose new box can stay at the same offset from
        its own anchor keeps that side of the marker instead of taking a
        different free slot; this is what stops adjacent frames from swapping
        labels while the Moon turns.  The hint is only a preference: a blocked
        slot still moves.
    """
    if max_labels < 0:
        raise MoonlibError("max_labels cannot be negative.")
    if language not in LANGUAGES:
        raise MoonlibError(
            f"language must be one of {', '.join(LANGUAGES)}; got {language!r}."
        )
    if satellite not in ("full", "letter"):
        raise MoonlibError(
            f"satellite must be 'full' or 'letter'; got {satellite!r}."
        )
    # Everything below is in "label heights": the frame's own pixel count is an
    # implementation detail of whoever asked for the plan, so a plan at another
    # font size comes out as the same plan, scaled.
    unit = max(float(font_px), 6.0) / _DEFAULT_FONT_PX
    allowed = None if kinds is None else {str(kind) for kind in kinds}
    wanted = None if classes is None else {str(key) for key in classes}
    if wanted is not None:
        unknown = sorted(wanted - set(FEATURE_CLASSES))
        if unknown:
            raise MoonlibError(
                f"unknown landform class {unknown[0]!r}; expected one of "
                f"{', '.join(FEATURE_CLASSES)}."
            )
    highlighted = (
        frozenset() if highlight is None else {_name_key(name) for name in highlight}
    )
    lunar100_active = bool(lunar100) or (
        wanted is not None and "lunar100" in wanted
    )
    related_names = (
        frozenset(related_crater_names(features, related))
        if related is not None else frozenset()
    )
    priority_names = frozenset(load_priority_features())
    preferred_offsets: Dict[str, Tuple[float, float]] = {}
    if preferred:
        for name, offset in preferred.items():
            if not isinstance(offset, (tuple, list)) or len(offset) != 2:
                continue
            try:
                dx, dy = float(offset[0]), float(offset[1])
            except (TypeError, ValueError):
                continue
            if math.isfinite(dx) and math.isfinite(dy):
                preferred_offsets[str(name)] = (dx, dy)
    projected = frame.project(
        [feature.lat_deg for feature in features],
        [feature.lon_deg for feature in features],
        elevation_km,
    )
    x = np.asarray(projected["x"], dtype=np.float64)
    y = np.asarray(projected["y"], dtype=np.float64)
    facing = np.asarray(projected["facing"])
    incidence = np.asarray(projected["incidence_deg"], dtype=np.float64)
    distance = np.asarray(projected["distance_km"], dtype=np.float64)

    if terrain is not None:
        # Two passes, because a full-disk plan carries ten thousand names and
        # the raster is 2 GB: project everything on the sphere first, then ask
        # the terrain only about the points that could still be in the picture
        # once they are standing on it.  That second set is the frame grown by
        # _elevation_slack_px -- the most a point can move -- so nothing that
        # the elevation could pull into frame is missed, and the far-side names,
        # a quarter of the catalogue, are never sampled at all.  The pixels that
        # come back are the ones this plan reports: a feature the ground pushes
        # over the limb is dropped by the same test that drops one that was
        # never in frame.
        #
        # Craters and the traced linear features are lifted; the large area
        # classes are not.  A maria's DEM height is an average over a
        # basin-sized, irregular patch, and standing its single central point
        # on that average pulled the label away from the middle of the patch
        # near the limb -- the correction helped the craters and hurt exactly
        # the large landforms this page shows most of.
        latitude = np.array([feature.lat_deg for feature in features], dtype=np.float64)
        longitude = np.array([feature.lon_deg for feature in features], dtype=np.float64)
        liftable = np.array([
            feature_class(feature.kind, feature.diameter_km) in _TERRAIN_LIFT_CLASSES
            for feature in features
        ], dtype=bool)
        slack = _elevation_slack_px(frame)
        near = (
            facing
            & (x >= -slack)
            & (x <= frame.width - 1 + slack)
            & (y >= -slack)
            & (y <= frame.height - 1 + slack)
        )
        lifted_index = np.nonzero(near & liftable)[0]
        if lifted_index.size:
            level = _terrain_level(terrain, frame, terrain_level)
            heights = np.asarray(
                terrain.height_km(
                    longitude[lifted_index], latitude[lifted_index], level
                ),
                dtype=np.float64,
            )
            lifted = frame.project(
                latitude[lifted_index], longitude[lifted_index], heights
            )
            x[lifted_index] = lifted["x"]
            y[lifted_index] = lifted["y"]
            facing[lifted_index] = lifted["facing"]
            incidence[lifted_index] = lifted["incidence_deg"]
            distance[lifted_index] = lifted["distance_km"]

    radius = frame.apparent_radius_px(
        np.array([feature.diameter_km for feature in features], dtype=np.float64), distance
    )

    inside = (
        facing
        & (x >= 0.0)
        & (x <= frame.width - 1)
        & (y >= 0.0)
        & (y <= frame.height - 1)
    )
    centre_x = 0.5 * (frame.width - 1)
    centre_y = 0.5 * (frame.height - 1)
    half_diagonal = max(1.0, math.hypot(centre_x, centre_y))

    # 线性地貌: admit a feature whose centre is outside the frame when a
    # traced piece of its outline is inside it, and anchor its caption on that
    # visible piece.  This is what makes a rille's name follow the part of the
    # rille the reader is actually looking at.
    margin = max(frame.width, frame.height)
    for index, feature in enumerate(features):
        if inside[index] or not facing[index]:
            continue
        group = feature_class(feature.kind, feature.diameter_km)
        if group not in _LINEAR_LABEL_CLASSES:
            continue
        if not (-margin <= float(x[index]) <= frame.width - 1 + margin
                and -margin <= float(y[index]) <= frame.height - 1 + margin):
            continue
        parts = line_parts(outline_for(feature.name_en) or {})
        points = [point for part in parts for point in part]
        if not points:
            points, _closed = _catalogue_outline(feature.name_en)
        if not points or len(points) < 2:
            continue
        lat = np.array([point[1] for point in points], dtype=np.float64)
        lon = np.array([point[0] for point in points], dtype=np.float64)
        try:
            traced = frame.project(lat, lon)
        except Exception:
            continue
        tx = np.asarray(traced["x"], dtype=np.float64)
        ty = np.asarray(traced["y"], dtype=np.float64)
        visible = (
            np.asarray(traced["facing"], dtype=bool)
            & (tx >= 0.0) & (tx <= frame.width - 1)
            & (ty >= 0.0) & (ty <= frame.height - 1)
        )
        if int(visible.sum()) < 2:
            continue
        visible_index = np.nonzero(visible)[0]
        distances = (tx[visible_index] - centre_x) ** 2 + (ty[visible_index] - centre_y) ** 2
        best = int(visible_index[int(np.argmin(distances))])
        x[index] = tx[best]
        y[index] = ty[best]
        incidence[index] = float(
            np.asarray(traced["incidence_deg"], dtype=np.float64)[best]
        )
        inside[index] = True

    # 针对选框标注: the box is a sky-space rectangle around a point, and the
    # features inside it get their own, much finer size floor and a second
    # budget.  Membership is measured in frame pixels, so it follows the same
    # projection the names do; a circle and a rectangle differ only by aspect.
    in_focus = np.zeros(len(features), dtype=bool)
    if focus and focus.get("radius_deg", 0.0) > 0.0:
        focus_at = frame.project([focus["lat_deg"]], [focus["lon_deg"]], 0.0)
        focus_x = float(focus_at["x"][0])
        focus_y = float(focus_at["y"][0])
        focus_radius = math.radians(float(focus["radius_deg"])) / max(
            frame.pixel_scale, 1e-12
        )
        focus_aspect = max(0.05, float(focus.get("aspect", 1.0)))
        turn = math.radians(float(focus.get("rotation_deg", 0.0)))
        cos_turn, sin_turn = math.cos(turn), math.sin(turn)
        dx = x - focus_x
        dy = y - focus_y
        u = dx * cos_turn + dy * sin_turn
        v = -dx * sin_turn + dy * cos_turn
        in_focus = (
            (u / max(focus_radius, 1e-9)) ** 2
            + (v / max(focus_radius * focus_aspect, 1e-9)) ** 2
            <= 1.0
        )

    candidates: List[Tuple[float, int, str]] = []
    terminator_altitudes: Dict[int, float] = {}
    groups: Dict[int, str] = {}
    weights: Dict[int, int] = {}
    font_sizes: Dict[int, float] = {}
    unlit = too_small = in_frame = 0
    for index, feature in enumerate(features):
        if not inside[index]:
            continue
        in_frame += 1
        if allowed is not None and feature.kind not in allowed:
            continue
        group = feature_class(feature.kind, feature.diameter_km)
        # Main craters and their lettered satellites are one family typeset at
        # two sizes; the difference is the reader's 字号强调 setting.  Other
        # classes keep the plan's base size.
        item_font = float(font_px)
        if group == "crater":
            letter = _satellite_letter(feature.name_en)
            item_font = max(
                6.0,
                float(font_px) + (-0.5 * float(crater_emphasis)
                                  if letter else 0.5 * float(crater_emphasis)),
            )
        font_sizes[index] = item_font
        # The Lunar 100 rows are an independent list; they exist only while the
        # switch is on, and their duplicates of gazetteer names are deliberate.
        if group == "lunar100" and not lunar100_active:
            continue
        if (
            wanted is not None
            and group not in wanted
            and not (group == "lunar100" and lunar100_active)
        ):
            continue
        # 卫星坑 off: the IAU letter is the whole membership test.  A crater
        # named "Abbe B" is a satellite of Abbe; the plain "Abbe" is not.
        if not satellites and _satellite_letter(feature.name_en):
            continue
        # Landing sites are exempt from the size floor: a 1 km site is a dot on
        # a full disk, and it is still the thing the reader is looking for.
        # Lunar 100 entries are exempt too: several are a dome field, a ray or a
        # rille with no published diameter, and the list's point is that they
        # are worth finding.  Inside the focus box the floor is much lower --
        # that is what "更高密度的标注" means, and the second budget below turns
        # it into names.
        focus_here = bool(in_focus[index])
        floor = min_radius_px * (0.35 if focus_here else 1.0)
        weight = label_weight(feature, group)
        # Tier 0 is an overlay list: it is shown even when the ordinary size
        # floor would drop it.
        exempt = (is_landing_site(feature) or group == "lunar100"
                  or weight == 0)
        if not exempt and (
            feature.diameter_km < min_diameter_km or radius[index] < floor
        ):
            too_small += 1
            continue
        luminous = float(incidence[index]) < 90.0
        if not luminous:
            unlit += 1
            if only_illuminated:
                continue
        if (terminator_diameters is not None
                and 0 < feature.diameter_km
                and terminator_diameters[0] <= feature.diameter_km <= terminator_diameters[1]
                and group in {"basin", "crater", "rima", "vallis", "mons", "dorsum",
                              "rupes", "catena", "promontorium", "dome", "pit"}):
            sun_altitude = 90.0 - float(incidence[index])
            low, high = observing_solar_altitudes(feature.diameter_km)
            if low <= sun_altitude <= high:
                terminator_altitudes[index] = sun_altitude
        centrality = 1.0 - min(
            1.0, math.hypot(float(x[index]) - centre_x, float(y[index]) - centre_y) / half_diagonal
        )
        score = (
            _size_score(float(radius[index]), unit)
            + _KIND_BONUS.get(feature.kind, 0.0)
            + (_HIGHLIGHT_BONUS if _name_key(feature.name_en) in highlighted else 0.0)
            + (_LUNAR100_BONUS if group == "lunar100" else 0.0)
            + (_PRIORITY_BONUS
               if _name_key(feature.name_en) in priority_names else 0.0)
            + 6.0 * centrality
            + (0.0 if luminous else -8.0)
        )
        groups[index] = group
        weights[index] = weight
        family = _family(feature.kind, group)
        # Only the sites themselves are exempt: a landmark inside one is a name
        # like any other.  `_family` cannot tell them apart -- both are `Statio`
        # -- so the decision is made here, where the feature is in hand.
        if family == "sites" and not is_landing_site(feature):
            family = "other"
        candidates.append((score, index, family))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    terminator_candidates = [item for item in candidates if item[1] in terminator_altitudes]
    # The ordinary layout spends its budget from the highest tier down.  Tier 0
    # is not part of this budget: it is an overlay and is placed after the rest,
    # without collision tests, so the ordinary labels it lands on stay put.
    forced_indices: Set[int] = set()
    forced_candidates: List[Tuple[float, int, str]] = []
    if max_labels == 0:
        chosen, over_budget = [], len(candidates)
    else:
        forced_candidates = [item for item in candidates
                             if weights.get(item[1]) == 0]
        forced_indices = {item[1] for item in forced_candidates}
        normal = [item for item in candidates if weights.get(item[1]) != 0]
        chosen = [item for item in terminator_candidates
                  if item[1] not in forced_indices][:max_labels]
        recommended = {item[1] for item in chosen}
        normal = [item for item in normal if item[1] not in recommended]
        # 月海 gets the top ordinary tier *and* a reserved share of the budget:
        # the family round-robin alone could still leave Wet Sea or Sea of
        # Nectar unnamed at the default density.  The quota grows with the
        # label budget; at a generous budget every named sea is kept.  Lakes,
        # bays and marshes stay at the high ordinary tier below it.
        maria = [item for item in normal if groups.get(item[1]) == "mare"]
        quota = len(maria) if max_labels >= len(maria) else max(
            2, int(round(max_labels * 0.5)))
        name_maria = maria[:min(quota, max_labels - len(chosen))]
        chosen.extend(name_maria)
        named_maria = {item[1] for item in name_maria}
        normal = [item for item in normal if item[1] not in named_maria]
        # Above the default 30 labels, the density slider is asking for more
        # *area* first, not for a field of small craters.  Fill the remaining
        # slots with named tracts in descending size, keep a few main-crater
        # slots so the picture still has landmarks, and only then walk tiers.
        if max_labels > 30:
            keep_craters = min(6, max(3, int(round(max_labels * 0.10))))
            region_budget = max(0, max_labels - keep_craters)
            region_candidates = [
                item for item in normal
                if groups.get(item[1]) in _NAMED_REGION_GROUPS
            ]
            region_candidates.sort(key=lambda item: (
                -float(features[item[1]].diameter_km), -item[0], item[1]))
            extra = region_candidates[:max(0, region_budget - len(chosen))]
            chosen.extend(extra)
            chosen_ids = {item[1] for item in chosen}
            normal = [item for item in normal if item[1] not in chosen_ids
                      and groups.get(item[1]) not in _NAMED_REGION_GROUPS]
        # Experimental 主坑保留位: take the best unlettered craters before the
        # ordinary tier walk.  This is what makes a map-like full disk show
        # Tycho/Copernicus instead of spending every slot on broad maria.
        reserve = min(
            max(0, int(crater_reserve)),
            max(0, max_labels - len(chosen)),
        )
        if reserve:
            reserved = []
            for item in normal:
                feature = features[item[1]]
                if (groups.get(item[1]) != "crater"
                        or _satellite_letter(feature.name_en) is not None):
                    continue
                reserved.append(item)
                if len(reserved) >= reserve:
                    break
            chosen.extend(reserved)
            reserved_ids = {item[1] for item in reserved}
            normal = [item for item in normal if item[1] not in reserved_ids]
        remaining = max(0, max_labels - len(chosen))
        over_budget = 0
        for tier in range(1, 6):
            bucket = [item for item in normal if weights.get(item[1]) == tier]
            if not bucket or remaining <= 0:
                over_budget += len(bucket)
                continue
            picked, left = _select_by_family(bucket, remaining)
            chosen.extend(picked)
            over_budget += left
            remaining -= len(picked)
        chosen.sort(key=lambda item: (item[1] not in recommended,
                                      weights.get(item[1], 5), -item[0], item[1]))
    # 针对选框标注: a second budget spent only inside the box, so the box can be
    # denser without changing how many names the rest of the Moon gets.
    if focus is not None and max_labels > 0:
        already = {index for _score, index, _family in chosen}
        focus_candidates = [
            item for item in candidates
            if in_focus[item[1]] and item[1] not in already
            and weights.get(item[1]) != 0
        ]
        focus_budget = max(8, int(round(max_labels * 0.8)))
        focus_chosen, _focus_over = _select_by_family(focus_candidates, focus_budget)
        chosen.extend(focus_chosen)
    # Sites were taken first and are not counted against the budget.
    over_budget = max(0, over_budget)
    # Landmarks first: the highlighted showpieces, and each family's leader.
    # They are what a reader looks for, so their captions reserve space before
    # the ordinary dots are allowed to claim any.
    important_indices = {candidates[0][1]} if candidates else set()
    seen_families = set()
    for _score, _index, family_name in candidates:
        if family_name not in seen_families:
            seen_families.add(family_name)
            important_indices.add(_index)
    if highlight:
        important_indices.update(
            index for index, feature in enumerate(features)
            if any(name in feature.name_en for name in highlight)
        )
    # The broad tracts are the first thing the density slider adds; give their
    # captions the first claim on placement as well, or a crowded frame can
    # still report them selected while every one is unplaced.
    important_indices.update(
        index for index, group in groups.items()
        if group in _NAMED_REGION_GROUPS
    )
    # The Lunar 100 entries are the reason the switch was turned on; give their
    # captions the first claim on the layout.
    important_indices.update(forced_indices)
    important_indices.update(terminator_altitudes)
    # Tier 0 is painted on top of the ordinary result: keep its markers and
    # captions, but do not feed it back into the collision grid.
    chosen.extend(forced_candidates)

    if center_on_rim and terrain is not None:
        # The catalogue centre projects onto the ground under it; the rim the
        # renderer drew is a circle stood *on* that ground, and near the limb
        # its picture is centred somewhere else.  Move only the chosen markers
        # -- at most a few dozen rims -- and only when the projected polygon is
        # a sane shape rather than a rim crossing the limb.
        for _score, index, _family_name in chosen:
            if groups.get(index) not in _RIM_CENTRED_CLASSES:
                continue
            feature = features[index]
            anchor = rim_anchor(
                frame,
                float(feature.lat_deg),
                float(feature.lon_deg),
                float(feature.diameter_km),
                terrain=terrain,
                terrain_level=terrain_level,
            )
            if anchor is None:
                # The rim crosses the limb, so there is no closed polygon to
                # measure.  Stand the marker on the feature's own mean height
                # instead: that is the part of the offset the user sees even
                # when the outline has already been dropped for honesty.
                level = _terrain_level(terrain, frame, terrain_level)
                height = _mean_landform_height(
                    terrain,
                    float(feature.lat_deg),
                    float(feature.lon_deg),
                    float(feature.diameter_km),
                    level,
                )
                lifted = frame.project(
                    [float(feature.lat_deg)], [float(feature.lon_deg)], height
                )
                anchor = (float(lifted["x"][0]), float(lifted["y"][0]))
            limit = max(2.0 * float(radius[index]), 8.0 * unit)
            if math.hypot(anchor[0] - float(x[index]),
                          anchor[1] - float(y[index])) > limit:
                # A rim that crosses the limb can still close in the picture;
                # its centroid is then an artefact of the warp, not a centre.
                continue
            x[index] = anchor[0]
            y[index] = anchor[1]

    max_marker = _MAX_MARKER_PX * unit
    padding = 3.0 * unit if padding_px is None else float(padding_px)
    label_height = font_px * 1.25
    boxes: List[Tuple[float, float, float, float]] = []
    markers: List[Tuple[float, float, float, float]] = []
    for _score, index, _family_name in chosen:
        marker = min(float(radius[index]), max_marker) + unit
        markers.append(
            (
                float(x[index]) - marker,
                float(y[index]) - marker,
                2.0 * marker,
                2.0 * marker,
            )
        )

    # Every caption is arranged at once rather than one after another: the
    # collision test has to see the whole set, and the reflow can only free room
    # if it may move captions that are already down.  The budget has been spent
    # by now, so nothing is held back in reserve here.
    gap = 2.0 * unit          # proportional, so a plan scales with the frame
    wanted = []
    for order, (_score, index, _family_name) in enumerate(chosen):
        if index in forced_indices:
            continue
        item_font = float(font_sizes.get(index, font_px))
        item_height = item_font * 1.25
        wanted.append({
            "key": index,
            "anchor": (float(x[index]), float(y[index])),
            # The obstacle a caption keeps clear of is the *drawn* locator, not
            # the whole projected feature.  Using the apparent radius here put a
            # 26 px no-go circle around a two-pixel dot and pushed every name of
            # a large, unoutlined feature a line-height away from its marker.
            "radius_px": marker_radius_px(float(radius[index]), item_font),
            "width": estimate_text_width(
                _display_label(features[index], language, satellite,
                               crater_suffix), item_font)
            + 2.0 * padding,
            "height": item_height,
            "font_px": item_font,
            "priority": order,
            "important": index in important_indices,
            "region": bool(region) and groups.get(index) in _REGION_CLASSES,
            # A drawn crater rim is a shape: set the name inside it, centred,
            # rather than hanging it off the right of the marker.  The bezel
            # is a preference, not a hard rule -- a long name may be wider
            # than a small crater, and centring it still reads as that
            # crater's caption; if the centre is already taken the ordinary
            # offsets and beside-the-marker slots follow.
            "centred": bool(
                groups.get(index) == "crater"
                and float(radius[index]) >= outline_min_radius_px
            ),
            "preferred": preferred_offsets.get(feature.name_en),
        })
    region_keys = {entry["key"] for entry in wanted if entry["region"]}
    #: A caption this far from its marker earns a leader line.  Below it the
    #: name is simply beside its dot, and a line there is ink with no job.
    leader_threshold = max(8.0 * unit, _LEADER_DISTANCE * font_px)
    if avoid_overlap:
        placements, _arranged_leaders, _omitted = arrange_labels(
            wanted, frame.width, frame.height, gap=gap, obstacles=obstacles or ())
        # Decide the lines from the *arranged* picture, then lay it out once
        # more with that decision: the captions that do not need a line stop
        # reserving its corridor, which is room for the ones that do.  One
        # further pass is the whole adjustment -- repeating it would chase the
        # layout around a loop with no fixed point.
        for entry in wanted:
            rect = placements.get(entry["key"])
            entry["leader"] = rect is not None and (
                label_distance(entry["anchor"], rect) > leader_threshold)
        placements, _arranged_leaders, _omitted = arrange_labels(
            wanted, frame.width, frame.height, gap=gap, obstacles=obstacles or ())
    else:
        # 停用避让: every chosen name gets its nearest slot regardless of what
        # is already there.  The result can overlap, which is the point -- at
        # the highest densities the alternative is names that never appear.
        placements = {}
        for entry in wanted:
            if entry["region"] or entry.get("centred"):
                # 停用避让 keeps a region/centred caption's own rule: its name
                # belongs on the formation/inside the rim, not in the first
                # free slot beside it.
                placements[entry["key"]] = _centred_label(
                    entry["anchor"], float(entry["width"]), float(entry["height"]),
                    frame.width, frame.height)
                continue
            box = _place_label(
                float(entry["anchor"][0]), float(entry["anchor"][1]),
                marker_radius_px(float(entry["radius_px"]), font_px),
                float(entry["width"]), float(entry["height"]),
                frame.width, frame.height, (), 0.0, unit=1.0,
            )
            if box is not None:
                placements[entry["key"]] = box
    # Tier 0 is the overlay list.  Give every member a slot without testing it
    # against the ordinary captions; if even the frame has no free slot, clamp a
    # centered caption into the frame so "全部显示" remains true.
    for _score, index, _family_name in forced_candidates:
        if index in placements:
            continue
        text = _display_label(features[index], language, satellite, crater_suffix)
        item_font = float(font_sizes.get(index, font_px))
        item_height = item_font * 1.25
        width = estimate_text_width(text, item_font) + 2.0 * padding
        height = item_height
        box = None
        if region and groups.get(index) in _REGION_CLASSES:
            box = _centred_label((float(x[index]), float(y[index])),
                                 width, height, frame.width, frame.height)
        if box is None:
            box = _place_label(
                float(x[index]), float(y[index]),
                marker_radius_px(float(radius[index]), item_font), width, height,
                frame.width, frame.height, obstacles or (), 0.0, unit=1.0,
            )
        if box is None:
            left = min(max(2.0, float(x[index]) - width / 2.0),
                       max(2.0, frame.width - width - 2.0))
            top = min(max(2.0, float(y[index]) - height / 2.0),
                      max(2.0, frame.height - height - 2.0))
            box = (left, top, width, height)
        placements[index] = box

    items: List[Annotation] = []
    unplaced = 0
    for score, index, _family_name in chosen:
        feature = features[index]
        text = _display_label(feature, language, satellite, crater_suffix)
        item_font = float(font_sizes.get(index, font_px))
        item_height = item_font * 1.25
        width = estimate_text_width(text, item_font) + 2.0 * padding
        marker = min(float(radius[index]), max_marker)
        rect = placements.get(index)
        placement = None if rect is None else (float(rect[0]), float(rect[1]))
        if placement is None:
            unplaced += 1
            label_x = label_y = None
            leader = False
        else:
            label_x, label_y = placement
            boxes.append((label_x, label_y, width, item_height))
            # The line is a re-attachment, not decoration: it appears only when
            # the caption had to step away from its marker by more than the
            # threshold above.  A name set beside its dot -- and a region name
            # set across its own formation -- gets none.
            leader = (
                label_distance((float(x[index]), float(y[index])),
                               (label_x, label_y, width, label_height))
                > leader_threshold
            )
        outline = None
        if (
            # Tier 0 is laid out after the budget, but a basin's rim is still
            # the shape that says how big it is.  Skipping every forced item
            # is why the 大型撞击盆地 circles disappeared when basins became an
            # always-on overlay; only the basin is allowed back in.
            (index not in forced_indices or groups.get(index) == "basin")
            and groups.get(index) in _OUTLINE_CLASSES
            and float(radius[index]) >= outline_min_radius_px
        ):
            outline = rim_outline(
                frame,
                float(feature.lat_deg),
                float(feature.lon_deg),
                float(feature.diameter_km),
                points=int(outline_points),
                terrain=(
                    terrain
                    if groups.get(index) in _TERRAIN_LIFT_CLASSES
                    else None
                ),
                terrain_level=terrain_level,
            )
        items.append(
            Annotation(
                name_en=feature.name_en,
                name_zh=feature.name_zh,
                kind=feature.kind,
                lat_deg=float(feature.lat_deg),
                lon_deg=float(feature.lon_deg),
                diameter_km=float(feature.diameter_km),
                x=float(x[index]),
                y=float(y[index]),
                radius_px=float(radius[index]),
                incidence_deg=float(incidence[index]),
                illuminated=float(incidence[index]) < 90.0,
                score=float(score),
                label=text,
                label_x=label_x,
                label_y=label_y,
                label_w=width,
                label_h=item_height,
                font_px=item_font,
                leader=bool(leader),
                outline=outline,
                feature_class=groups.get(index, "other"),
                highlight=feature.name_en in related_names,
                region=index in region_keys,
            )
        )

    if related_names:
        # The family may be larger than the label budget.  Those members still
        # get a marker (and a rim when they are big enough) so the selection can
        # show the parent-and-satellites relationship; they simply carry no
        # caption, and adding them does not change any caption already placed.
        present = {item.name_en for item in items}
        for index, feature in enumerate(features):
            if feature.name_en not in related_names or feature.name_en in present:
                continue
            if not bool(inside[index]):
                continue
            if only_illuminated and float(incidence[index]) >= 90.0:
                continue
            group = feature_class(feature.kind, feature.diameter_km)
            outline = None
            if (
                group in _OUTLINE_CLASSES
                and float(radius[index]) >= outline_min_radius_px
            ):
                outline = rim_outline(
                    frame,
                    float(feature.lat_deg),
                    float(feature.lon_deg),
                    float(feature.diameter_km),
                    points=int(outline_points),
                    terrain=terrain if group in _TERRAIN_LIFT_CLASSES else None,
                    terrain_level=terrain_level,
                )
            items.append(
                Annotation(
                    name_en=feature.name_en,
                    name_zh=feature.name_zh,
                    kind=feature.kind,
                    lat_deg=float(feature.lat_deg),
                    lon_deg=float(feature.lon_deg),
                    diameter_km=float(feature.diameter_km),
                    x=float(x[index]),
                    y=float(y[index]),
                    radius_px=float(radius[index]),
                    incidence_deg=float(incidence[index]),
                    illuminated=float(incidence[index]) < 90.0,
                    score=0.0,
                    label="",
                    label_x=None,
                    label_y=None,
                    label_w=0.0,
                    label_h=0.0,
                    leader=False,
                    outline=outline,
                    feature_class=group,
                    highlight=True,
                )
            )

    items = _attach_catalogue_outlines(
        frame, items, terrain=terrain, terrain_level=terrain_level)
    return AnnotationPlan(
        frame=frame,
        items=tuple(items),
        catalogue_size=len(features),
        in_frame=in_frame,
        unlit=unlit,
        too_small=too_small,
        over_budget=over_budget,
        unplaced=unplaced,
        font_px=float(font_px),
        language=language,
        related=related,
        terminator_targets=tuple({
            "en": features[index].name_en,
            "zh": features[index].name_zh,
            "lon": features[index].lon_deg,
            "lat": features[index].lat_deg,
            "class": groups[index],
            "km": features[index].diameter_km,
            "solar_altitude_deg": terminator_altitudes[index],
        } for _, index, _ in terminator_candidates),
    )



def _catalogue_outline(name_en: str):
    """(points, closed) for a catalogue outline, or (None, False).

    Circles are left to :func:`rim_outline`; only the features that model does
    not cover come back here.
    """
    entry = outline_for(name_en)
    if not entry or entry.get("bbox_only"):
        return None, False
    kind = entry.get("kind")
    if kind in ("line", "centerline"):
        # A mountain chain's IAU outline is a closed ring even when its label
        # carries a centreline for typesetting (Montes Rook, Montes Cordillera
        # wrap a whole basin).  Paint the ring; only fall back to the trace when
        # there is no ring to paint.
        ring = entry.get("ring") or []
        if len(ring) >= 3:
            return ring, True
        path = entry.get("path") or []
        return (path, False) if len(path) >= 2 else (None, False)
    if kind == "point":
        geometry = entry.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []
        if geometry.get("type") == "Polygon" and coordinates:
            ring = coordinates[0]
        elif geometry.get("type") == "MultiPolygon" and coordinates:
            ring = coordinates[0][0]
        else:
            return None, False
        return (ring, True) if len(ring) >= 3 else (None, False)
    return None, False


def _west_to_east(points: Sequence[Tuple[float, float]]) -> bool:
    """Does this ground path run from its western end to its eastern end?

    Longitudes wrap at ±180°, so the comparison is on the signed short arc.
    A closed ring whose first and last points coincide has no direction and
    returns True; the page then chooses the upright window as before.
    """
    if len(points) < 2:
        return True
    delta = float(points[-1][0]) - float(points[0][0])
    while delta > 180.0:
        delta -= 360.0
    while delta < -180.0:
        delta += 360.0
    return delta >= 0.0


def _inset_ring(points: Sequence[Tuple[float, float]],
                factor: float = 0.82) -> Tuple[Tuple[float, float], ...]:
    """A closed ring pulled towards its centroid, for a caption in the middle.

    The catalogue has one ring, not an inner and an outer edge; shrinking it
    about the centre is the cheap stand-in for the circle between the two that
    a chart would use.  Longitudes are unwrapped around the first point so a
    ring crossing the antimeridian does not fold onto its seam.
    """
    if len(points) < 3:
        return tuple(points)
    reference = float(points[0][0])
    unwrapped: List[Tuple[float, float]] = []
    for lon, lat in points:
        value = float(lon)
        while value - reference > 180.0:
            value -= 360.0
        while value - reference < -180.0:
            value += 360.0
        unwrapped.append((value, float(lat)))
    centre_lon = sum(point[0] for point in unwrapped) / len(unwrapped)
    centre_lat = sum(point[1] for point in unwrapped) / len(unwrapped)
    return tuple(
        (centre_lon + (lon - centre_lon) * factor,
         centre_lat + (lat - centre_lat) * factor)
        for lon, lat in unwrapped
    )


def _attach_catalogue_outlines(
    frame: FrameProjection, items: Sequence[Annotation],
    *, terrain: Optional[MoonTerrain] = None,
    terrain_level: Optional[int] = None,
) -> List[Annotation]:
    """Project each feature's IAU outline into frame pixels.

    Each line part is projected individually and discarded if it crosses the
    limb. The trace is projected at the **ground elevation under each point**
    -- not on the reference sphere -- because that is where the renderer drew
    it.  Near the limb a mountain a few kilometres high projects outward from
    the sphere by several pixels, which is exactly the offset the rilles and
    ridges showed while the crater rims (already lifted by ``rim_outline``)
    lined up.
    """
    lifted: List[Annotation] = []
    level = _terrain_level(terrain, frame, terrain_level) if terrain is not None else None

    def project(points: Sequence[Tuple[float, float]]):
        lat = np.array([point[1] for point in points], dtype=np.float64)
        lon = np.array([point[0] for point in points], dtype=np.float64)
        try:
            if terrain is not None:
                heights = np.nan_to_num(
                    np.asarray(terrain.height_km(lon, lat, int(level)),
                               dtype=np.float64),
                    nan=0.0,
                )
                projected = frame.project(lat, lon, heights)
            else:
                projected = frame.project(lat, lon)
        except Exception:
            return None
        facing = np.asarray(projected["facing"], dtype=bool)
        if facing.size and not bool(facing.all()):
            return None
        path = tuple(
            (float(x), float(y))
            for x, y in zip(projected["x"], projected["y"])
        )
        return path if len(path) >= 2 else None

    for item in items:
        entry = outline_for(item.name_en) or {}
        points, closed = _catalogue_outline(item.name_en)
        parts = line_parts(entry)
        paths = None
        if parts:
            paths = tuple(projected for part in parts
                          if (projected := project(part)) is not None)
        # The name follows the interior centreline when the catalogue has one;
        # the ring is only the painted outline.  For a rille the same path is
        # the trace, so this covers both.  A ring without a centreline keeps
        # the ring as its text path (a closed caption).
        path = None
        if item.outline_path is None and points:
            path = project(points)
        text_ground = None
        text_closed = False
        if entry.get("kind") in ("line", "centerline"):
            candidate = entry.get("path") or []
            if len(candidate) >= 2:
                text_ground = candidate
                # A mountain ring's typesetting path is itself a closed loop
                # (Montes Rook / Cordillera); the caption then runs round it.
                text_closed = bool(entry.get("path_closed"))
        if text_ground is None and points and closed:
            text_ground = _inset_ring(points)
            text_closed = True
        text_path = project(text_ground) if text_ground else None
        text_forward = _west_to_east(text_ground) if text_ground else True
        if path is not None or text_path is not None or paths is not None:
            # The path rides alongside ``outline`` rather than replacing it:
            # the projected rim is still the reference circle for the classes
            # that have one, and callers pick the shape they want to paint.
            lifted.append(replace(
                item,
                outline_path=path if path is not None else item.outline_path,
                outline_closed=closed,
                outline_paths=paths,
                text_path=text_path,
                text_forward=text_forward,
                text_closed=text_closed,
            ))
        else:
            lifted.append(item)
    return lifted

#: Directions a label is tried in, as (across, along) in screen axes where
#: +x is right and +y is down.  Right first, then left: a name reads outwards
#: from its marker, and the eye finds it before it finds one placed on top.
_LABEL_DIRECTIONS = (
    (1.0, 0.0),
    (-1.0, 0.0),
    (0.0, -1.0),
    (0.0, 1.0),
    (0.7, -0.7),
    (-0.7, -0.7),
    (0.7, 0.7),
    (-0.7, 0.7),
)


def _centred_label(
    anchor: Tuple[float, float],
    width: float,
    height: float,
    frame_width: float,
    frame_height: float,
) -> Tuple[float, float]:
    """Where a region caption sits when it is set across its own formation.

    Centred on the anchor and clamped into the frame; the caller keeps the
    caption even when the box is wider than the frame, so the clamp is applied
    to the *left edge* rather than to a negative maximum.
    """
    left = min(max(float(anchor[0]) - 0.5 * width, 0.0),
               max(0.0, float(frame_width) - width))
    top = min(max(float(anchor[1]) - 0.5 * height, 0.0),
              max(0.0, float(frame_height) - height))
    return left, top


def _place_label(
    x: float,
    y: float,
    marker_px: float,
    width: float,
    height: float,
    frame_width: int,
    frame_height: int,
    occupied: Sequence[Tuple[float, float, float, float]],
    margin_px: float,
    unit: float = 1.0,
) -> Optional[Tuple[float, float]]:
    """First free position for a label near ``(x, y)``, or ``None``.

    Candidate boxes start just outside the marker and are pushed further out
    along each direction until one fits, which is what lets a tight cluster of
    craters keep all of its names: the innermost label takes the near slot and
    the others step outwards.  *unit* is the label-height scale, so the gaps
    around a label grow with the type rather than staying 4 pixels wide on a
    10 000 px frame.
    """
    for step in range(4):
        gap = marker_px + (4.0 + step * (height + 3.0)) * unit
        for across, along in _LABEL_DIRECTIONS:
            if across > 0:
                left = x + gap
            elif across < 0:
                left = x - gap - width
            else:
                left = x - 0.5 * width
            if along > 0:
                top = y + gap
            elif along < 0:
                top = y - gap - height
            else:
                top = y - 0.5 * height
            left = min(max(left, margin_px), frame_width - margin_px - width)
            top = min(max(top, margin_px), frame_height - margin_px - height)
            box = (left, top, width, height)
            if _is_free(box, occupied):
                return left, top
    return None


def _is_free(
    box: Tuple[float, float, float, float],
    occupied: Sequence[Tuple[float, float, float, float]],
) -> bool:
    left, top, width, height = box
    right, bottom = left + width, top + height
    for other_left, other_top, other_width, other_height in occupied:
        if (
            left < other_left + other_width
            and other_left < right
            and top < other_top + other_height
            and other_top < bottom
        ):
            return False
    return True


def annotate_frame(
    frame: FrameProjection,
    features: Optional[Sequence[SurfaceFeature]] = None,
    **options: Any,
) -> AnnotationPlan:
    """Convenience wrapper: catalogue in, finished plan out.

    Unless the caller says otherwise, the curated showpiece catalogue is what
    counts as highlight-worthy, which is the only thing that puts Tycho on a
    full-disk label list ahead of crater rims that merely cover more pixels.
    """
    catalogue = features if features is not None else annotation_catalogue()
    if options.get("highlight") is None:
        options["highlight"] = [feature.name_en for feature in load_features()]
    return plan_annotations(frame, catalogue, **options)


# ---------------------------------------------------------------------------
# label placement: the pieces the layout is built from
# ---------------------------------------------------------------------------
#: Candidate directions, right first: the page's captions sit just to the right
#: of their locator, so the first character of the name is the one nearest the
#: point and the name reads outward from it.  The right diagonals follow, then
#: the other sides for the crowded cases.
_LABEL_ANGLES = (0.0, 45.0, -45.0, 22.5, -22.5, 67.5, -67.5,
                 90.0, -90.0, 135.0, -135.0, 157.5, -157.5,
                 112.5, -112.5, 180.0)

#: Three local distances per direction: against the feature, one gap out, and a
#: last resort further out -- enough reach to escape a crowded limb, not enough
#: to fling a caption into empty space.
_LABEL_REACH = (0.0, 1.0, 2.5)
#: Important captions -- landmarks, the ones a reader looks for -- may also try
#: far positions when every compact one is taken.  Only they pay for it, and
#: only after the compact search has failed.
_LABEL_REACH_EXTENDED = (4.0, 7.0, 11.0)

#: How far a caption may sit from its locator before the plan gives it a leader
#: line, in multiples of the type size.  The nearest legal slot is a marker
#: radius plus one gap away -- about 8 px at the default 13 px type -- and a
#: line drawn across that only doubled the ink around every dot: the name was
#: already beside the point it named.  A caption that had to step out further
#: is the one that needs to be re-attached.
_LEADER_DISTANCE = 1.2

#: An obstacle is the marker, not the whole feature.  A crater a hundred pixels
#: across would otherwise forbid captions everywhere inside it, which on a
#: whole-Moon view leaves no room around the most prominent features of all.
MARKER_HEIGHT_FRACTION = 0.45
MARKER_MIN_RADIUS_PX = 4.0


def marker_radius_px(radius_px: float, font_px: float) -> float:
    """Radius of the dot that stands for a feature, used as its obstacle size."""
    return min(float(radius_px), max(MARKER_MIN_RADIUS_PX, float(font_px) * MARKER_HEIGHT_FRACTION))


def outline_exit_distance(
    point: Tuple[float, float],
    angle_deg: float,
    outline: Sequence[Tuple[float, float]],
    fallback_radius_px: float,
) -> Optional[float]:
    """How far along *angle_deg* the rim of *outline* is, if it is in the way.

    A caption belongs outside the thing it names, and for a large feature the
    fixed radius is well inside the rim.  Casting the leader outward and taking
    the last crossing gives the distance at which the rim is cleared -- so a
    caption for a 200 px mare starts beyond it instead of on top of it.

    Returns ``None`` when the ray misses the outline (an occulted rim, or a
    feature whose outline does not close), leaving the caller to use the
    fallback.
    """
    if not outline or len(outline) < 2:
        return None
    radians = math.radians(angle_deg)
    dx, dy = math.cos(radians), math.sin(radians)
    ax, ay = float(point[0]), float(point[1])
    crossings: List[float] = []
    points = list(outline) + [outline[0]]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        # Solve a + t*d = p1 + u*(p2 - p1) for t >= 0 and u in [0, 1].
        ex, ey = x2 - x1, y2 - y1
        denominator = dx * ey - dy * ex
        if abs(denominator) < 1e-12:
            continue
        t = ((x1 - ax) * ey - (y1 - ay) * ex) / denominator
        u = ((x1 - ax) * dy - (y1 - ay) * dx) / denominator
        if t >= 0.0 and -1e-9 <= u <= 1.0 + 1e-9:
            crossings.append(t)
    if not crossings:
        return None
    return max(crossings)


# ---------------------------------------------------------------------------
# the placement itself: candidates, an index, a score, and a bounded reflow
# ---------------------------------------------------------------------------
def _rects_intersect(a: Tuple[float, float, float, float],
                     b: Tuple[float, float, float, float], padding: float = 0.0) -> bool:
    return not (a[0] + a[2] + padding <= b[0] or b[0] + b[2] + padding <= a[0]
                or a[1] + a[3] + padding <= b[1] or b[1] + b[3] + padding <= a[1])


def _segment_hits_rect(line: Tuple[float, float, float, float],
                       rect: Tuple[float, float, float, float], padding: float = 0.0) -> bool:
    x, y, w, h = rect[0] - padding, rect[1] - padding, rect[2] + 2 * padding, rect[3] + 2 * padding
    x1, y1, x2, y2 = line
    if max(x1, x2) < x or min(x1, x2) > x + w or max(y1, y2) < y or min(y1, y2) > y + h:
        return False
    if x <= x1 <= x + w and y <= y1 <= y + h:
        return True
    return (outline_exit_distance((x1, y1), 0.0, [(x, y), (x + w, y), (x + w, y + h), (x, y + h)], 0.0)
            is not None and _segment_crosses_box(line, (x, y, w, h)))


def _segment_crosses_box(line: Tuple[float, float, float, float],
                         rect: Tuple[float, float, float, float]) -> bool:
    x, y, w, h = rect
    edges = [((x, y), (x + w, y)), ((x + w, y), (x + w, y + h)),
             ((x + w, y + h), (x, y + h)), ((x, y + h), (x, y))]
    return any(_segments_cross(line, (a[0], a[1], b[0], b[1])) for a, b in edges)


def _segments_cross(first: Tuple[float, float, float, float],
                    second: Tuple[float, float, float, float]) -> bool:
    def side(px, py, qx, qy, rx, ry):
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)
    d1 = side(first[0], first[1], first[2], first[3], second[0], second[1])
    d2 = side(first[0], first[1], first[2], first[3], second[2], second[3])
    d3 = side(second[0], second[1], second[2], second[3], first[0], first[1])
    d4 = side(second[0], second[1], second[2], second[3], first[2], first[3])
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


class _Grid:
    """Uniform grid for neighbourhood queries.

    The layout asks "what is near this candidate?" thousands of times; comparing
    every caption with every other one is what made a dense view slow.

    Each key remembers the cells it occupies, so moving a caption during the
    reflow leaves the old cells behind instead of shadowing them -- a stale
    entry would make every later candidate near that spot pay for a caption that
    is no longer there -- and dropping one is a lookup rather than a walk over
    every bucket.
    """

    def __init__(self, cell: float) -> None:
        self.cell = max(8.0, float(cell))
        self.buckets: Dict[Tuple[int, int], Dict[Any, Any]] = {}
        self.cells: Dict[Any, Tuple[Tuple[int, int], ...]] = {}
        self.entries: Dict[Any, Tuple[Tuple[float, float, float, float], Any]] = {}

    def _keys(self, rect: Tuple[float, float, float, float], padding: float = 0.0):
        x0 = int((rect[0] - padding) // self.cell)
        y0 = int((rect[1] - padding) // self.cell)
        x1 = int((rect[0] + rect[2] + padding) // self.cell)
        y1 = int((rect[1] + rect[3] + padding) // self.cell)
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                yield gx, gy

    def put(self, key: Any, rect: Tuple[float, float, float, float], value: Any = None) -> None:
        self.remove(key)
        entry = (rect, value)
        cells = tuple(self._keys(rect))
        self.cells[key] = cells
        self.entries[key] = entry
        for cell in cells:
            self.buckets.setdefault(cell, {})[key] = entry

    def remove(self, key: Any) -> None:
        for cell in self.cells.pop(key, ()):
            bucket = self.buckets.get(cell)
            if bucket is None:
                continue
            bucket.pop(key, None)
            if not bucket:
                del self.buckets[cell]
        self.entries.pop(key, None)

    def near(self, rect: Tuple[float, float, float, float], padding: float = 0.0,
             exclude: Any = None) -> List[Any]:
        found: Dict[Any, Any] = {}
        for cell in self._keys(rect, padding):
            for key, entry in self.buckets.get(cell, {}).items():
                if key != exclude:
                    found[key] = entry
        return list(found.values())


def candidate_rects(
    anchor: Tuple[float, float],
    width: float,
    height: float,
    radius_px: float,
    gap: float,
    outline: Optional[Sequence[Tuple[float, float]]] = None,
    reach: Sequence[float] = _LABEL_REACH,
    region: bool = False,
    centred: bool = False,
) -> Iterator[Tuple[float, float, float, float]]:
    """Every place a caption for one feature may be tried, best guess first.

    A *region* caption -- a mare's name, say -- may be set across the middle of
    its own formation, so that centred box is tried before any of the positions
    beside the feature.  An outlined crater's caption gets the same first
    choice inside its rim.  An ordinary point feature's caption starts to its
    right; if another caption is already there, the ordinary positions follow.
    """
    ax, ay = float(anchor[0]), float(anchor[1])
    if region:
        yield (ax - 0.5 * width, ay - 0.5 * height, float(width), float(height))
    elif centred:
        # The middle first, then small shifts that still keep the caption
        # inside the rim.  `arrange_labels` tests each against what is already
        # there, so this is a preference, not a licence to overlap.
        for dx, dy in ((0.0, 0.0), (0.0, -0.8 * height), (0.0, 0.8 * height),
                       (-0.3 * width, 0.0), (0.3 * width, 0.0)):
            yield (ax + dx - 0.5 * width, ay + dy - 0.5 * height,
                   float(width), float(height))
    for reach in reach:
        for angle in _LABEL_ANGLES:
            radians = math.radians(angle)
            dx, dy = math.cos(radians), math.sin(radians)
            rim = outline_exit_distance((ax, ay), angle, outline or (), radius_px)
            distance = (rim if rim is not None else radius_px) + gap * (1.0 + reach)
            yield (ax + distance * dx - (width if dx < -0.1 else width / 2.0 if abs(dx) <= 0.1 else 0.0),
                   ay + distance * dy - (height if dy < -0.1 else height / 2.0 if abs(dy) <= 0.1 else 0.0),
                   float(width), float(height))


def score_candidate(rect: Tuple[float, float, float, float],
                    line: Tuple[float, float, float, float],
                    others: Sequence[Tuple[float, float, float, float]],
                    markers: Sequence[Tuple[float, float, float, float]],
                    gap: float,
                    conflicts: Optional[int] = None) -> float:
    """Lower is better: conflict first, then a short leader, then clearance.

    The clearance reward is capped, so an empty corner cannot pull a caption
    away from the feature it names just because nothing else is there.
    """
    if conflicts is None:
        conflicts = sum(_rects_intersect(rect, other, gap * 0.65) for other in others)
        conflicts += sum(_rects_intersect(rect, marker, gap * 0.3) for marker in markers)
        conflicts += sum(_segment_hits_rect(line, other, 1.0) for other in others)
        conflicts += sum(_segment_hits_rect(line, marker) for marker in markers)
    length = math.hypot(line[2] - line[0], line[3] - line[1])
    clearance = min((_rect_distance(rect, other) for other in list(others) + list(markers)),
                    default=gap * 3.0)
    # Distance dominates: the old weights rewarded an empty patch (clearance up
    # to 3 gaps) more than a short leader, so a name could step a long way out
    # just because nothing else was there.  Clearance is now a tie-breaker.
    return conflicts * 1e6 + 0.9 * length - 0.3 * min(clearance, gap * 3.0)


def _rect_distance(a: Tuple[float, float, float, float],
                   b: Tuple[float, float, float, float]) -> float:
    dx = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]), 0.0)
    dy = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]), 0.0)
    return math.hypot(dx, dy)


def leader_line(anchor: Tuple[float, float],
                rect: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """Shortest segment from the anchor to the caption box's edge."""
    ax, ay = anchor
    left, top, width, height = rect
    cx = min(max(ax, left), left + width)
    cy = min(max(ay, top), top + height)
    return (ax, ay, cx, cy)


def label_distance(anchor: Tuple[float, float],
                   rect: Tuple[float, float, float, float]) -> float:
    """How far a caption box's nearest edge is from the point it names."""
    ax, ay = anchor
    left, top, width, height = rect
    cx = min(max(ax, left), left + width)
    cy = min(max(ay, top), top + height)
    return math.hypot(ax - cx, ay - cy)


def _line_rect(line: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    x = min(line[0], line[2])
    y = min(line[1], line[3])
    return (x, y, abs(line[2] - line[0]), abs(line[3] - line[1]))


def arrange_labels(
    wanted: Sequence[Dict[str, Any]],
    width: float,
    height: float,
    gap: float = 8.0,
    *,
    max_labels: Optional[int] = None,
    obstacles: Sequence[Tuple[float, float, float, float]] = (),
) -> Tuple[Dict[Any, Any], Dict[Any, Any], Set[Any]]:
    """Lay captions out so that none of them collide, and say which ones fit.

    Each request is a mapping with ``key``, ``anchor`` (x, y), ``radius_px``,
    ``width``, ``height`` and optionally ``outline``, ``priority`` (lower goes
    first), ``important``, ``region`` and ``leader``.  ``leader`` says whether
    the caption is far enough from its marker to be re-attached by a line; it
    defaults to true, and a false caption leaves the corridor that line would
    have reserved free for the captions after it.  Returns ``(placements,
    leaders, omitted)``.

    Two tiers, and the order between them is the point.  A landmark is placed
    against an **empty** picture: while it is being arranged, the only markers
    that obstruct it are the other landmarks', because a single unnamed dot must
    not be able to veto the one caption a reader is looking for.  Ordinary
    captions are arranged afterwards, and a dot that ends up underneath a
    landmark's text or leader is dropped along with its label -- the landmark has
    already claimed that space, so the dot is what gives way.

    Within each tier the placement is greedy in priority order, then reflowed
    until nothing moves, and an important caption that finds no compact position
    may search further out before it is given up on.

    A request marked ``region`` names a tract rather than a point, so it may be
    set **across its own formation**: the centred box is tried first, it may
    cover its own marker, and a caption that ends up over its anchor is drawn
    without a leader.

    *obstacles* are rectangles in frame pixels that belong to something already
    on the picture -- a legend, an inset, a scale bar.  Captions and leaders
    treat them like any other caption: they are kept clear of, but they are not
    candidates themselves and they never take a slot from a name.

    A request may also carry ``preferred`` = ``(dx, dy)``, the offset its box
    had on the previous animation frame.  A free candidate near that offset
    wins over a nearer one on the other side of the marker, so a run of frames
    keeps each name on the same side while the feature itself moves.
    """
    ordered = sorted(wanted, key=lambda request: request.get("priority", 0))
    if max_labels is None:
        pool = list(ordered)
        reserve = list(ordered)
    else:
        pool = list(ordered)[: max(0, int(max_labels))]
        reserve = list(ordered)

    text: _Grid = _Grid(max(32.0, gap * 4.0))
    lines: _Grid = _Grid(max(32.0, gap * 4.0))
    marks: _Grid = _Grid(max(32.0, gap * 4.0))
    placements: Dict[Any, Any] = {}
    leaders: Dict[Any, Any] = {}
    registered: Dict[Any, Any] = {}          # markers currently acting as obstacles
    every_marker: Dict[Any, Any] = {}        # every marker, obstacle or not
    for index, rect in enumerate(obstacles):
        # A tuple key cannot collide with a feature key (the plan uses integer
        # indices; other callers use names), so an obstacle never shadows a name.
        box = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
        text.put(("__obstacle__", index), box, box)
    for request in pool:
        radius = marker_radius_px(request["radius_px"], request["height"])
        ax, ay = request["anchor"]
        every_marker[request["key"]] = (ax - radius, ay - radius, 2 * radius, 2 * radius)

    def register(key: Any) -> None:
        if key not in registered:
            registered[key] = every_marker[key]
            marks.put(key, every_marker[key], every_marker[key])

    def place(request: Dict[str, Any], rect) -> None:
        key = request["key"]
        line = leader_line(request["anchor"], rect)
        placements[key] = rect
        leaders[key] = line
        text.put(key, rect, rect)
        # A zero-length leader is not a line on the picture -- a region caption
        # covering its own anchor has none -- so it must not reserve space.  A
        # caption the caller has already decided is close enough to its locator
        # draws nothing either, and the corridor it would have held is free for
        # the captions after it.
        if request.get("leader", True) and (line[0] != line[2] or line[1] != line[3]):
            lines.put(key, _line_rect(line), line)
        else:
            lines.remove(key)

    def options(request: Dict[str, Any], extended: bool = False):
        """Scored candidates: conflict-free ones only, cheapest first."""
        reach = _LABEL_REACH_EXTENDED if extended else _LABEL_REACH
        for rect in candidate_rects(request["anchor"], request["width"], request["height"],
                                    request["radius_px"], gap, request.get("outline"), reach,
                                    region=bool(request.get("region")),
                                    centred=bool(request.get("centred"))):
            x, y, box_w, box_h = rect
            if x < gap or y < gap or x + box_w > width - gap or y + box_h > height - gap:
                continue
            line = leader_line(request["anchor"], rect)
            lx, ly, lw, lh = _line_rect(line)
            left, top = min(x, lx), min(y, ly)
            neighbourhood = (left, top, max(x + box_w, lx + lw) - left,
                             max(y + box_h, ly + lh) - top)
            others = [item[0] for item in text.near(neighbourhood, gap * 3.0, request["key"])]
            other_lines = [item[1] for item in lines.near(neighbourhood, gap * 3.0, request["key"])]
            own = registered.get(request["key"])
            other_marks = [item[1] for item in marks.near(neighbourhood, gap * 3.0, request["key"])
                           if item[1] is not own]
            if any(_rects_intersect(rect, other, gap * 0.65) for other in others):
                continue
            if any(_rects_intersect(rect, marker, gap * 0.3) for marker in other_marks):
                continue
            draws_line = bool(request.get("leader", True))
            if draws_line and any(_segment_hits_rect(line, other, 1.0)
                                  for other in others):
                continue
            if any(_segment_hits_rect(other, rect, 1.0) or
                   (draws_line and _segments_cross(line, other))
                   for other in other_lines):
                continue
            if draws_line and any(_segment_hits_rect(line, marker)
                                  for marker in other_marks):
                continue
            score = score_candidate(rect, line, others, other_marks, gap, conflicts=0)
            # A point caption belongs on the right of its locator: the first
            # character then sits nearest the point.  Among free candidates,
            # prefer any box wholly to the right; distance picks the closest.
            # Regions keep their centred/across-the-patch rule.
            anchor_x, _anchor_y = request["anchor"]
            if (not request.get("region") and not request.get("centred")
                    and rect[0] >= anchor_x - 0.5):
                score -= 1.0e3
            previous = request.get("preferred")
            if previous is not None:
                px = anchor_x + float(previous[0])
                py = request["anchor"][1] + float(previous[1])
                drift = math.hypot(rect[0] - px, rect[1] - py)
                # Exact reuse is worth much more than the right-of-marker
                # convention; a blocked slot still loses, because the candidate
                # loop has already discarded every conflicting box.
                score += -1.0e5 if drift < 3.0 else min(drift, 48.0) * 100.0
            yield (score, rect, line)

    def best(request: Dict[str, Any], extended: bool = False):
        found = list(options(request, extended))
        if found:
            return min(found, key=lambda item: item[0])
        # A landmark may look further out, once, after the compact search fails.
        if request.get("important") and not extended:
            return best(request, extended=True)
        return None

    def arrange_group(group: Sequence[Dict[str, Any]]) -> None:
        for _ in range(3):                   # placement, then at most two reflows
            moved = False
            for request in group:
                previous = placements.get(request["key"])
                found = best(request)
                if found is not None:
                    place(request, found[1])
                    moved = moved or previous != placements[request["key"]]
            if not moved:
                break

    def center_conflicts(marker) -> bool:
        """Is this centre already covered by a placed caption or its leader?"""
        # The grids hand back (rect, payload) pairs, so the box is item[0] and
        # a leader is item[1] -- reading the pair itself as a rectangle is how
        # this compared a float with a tuple.
        return (any(_rects_intersect(marker, item[0], gap * 0.3)
                    for item in text.near(marker, gap * 0.3))
                or any(_segment_hits_rect(item[1], marker)
                       for item in lines.near(marker, gap * 0.3)))

    fixed_keys = {request["key"] for request in pool if request.get("fixed")}
    protected = [request for request in pool
                 if request.get("important") or request.get("force")
                 or request["key"] in fixed_keys]
    for request in protected:
        register(request["key"])
        if request.get("fixed"):
            x, y = request["fixed"]
            place(request, (float(x), float(y), request["width"], request["height"]))
    arrange_group([request for request in protected if not request.get("fixed")])

    ordinary = []
    for request in pool:
        if request["key"] in {item["key"] for item in protected}:
            continue
        if center_conflicts(every_marker[request["key"]]):
            continue                          # the landmark got there first
        register(request["key"])
        ordinary.append(request)
    arrange_group(ordinary)

    if max_labels is not None:
        # Only the centres of captions that were actually placed obstruct the
        # refill; the reserve's own markers would forbid the space being filled.
        for key in [key for key in list(registered) if key not in placements]:
            marks.remove(key)
            registered.pop(key, None)
        for request in reserve:
            if len(placements) >= max_labels:
                break
            if request["key"] in placements:
                continue
            found = best(request)
            if found is not None:
                place(request, found[1])

    omitted = {request["key"] for request in reserve if request["key"] not in placements}
    return placements, leaders, omitted
