#!/usr/bin/env python3
"""Fetch PDS LDEM_128 and write a whole-Moon TIFF for the terrain pyramid.

The PDS raster is little-endian int16 in half metres, centred at 180°E.
The output has the same samples, centred at 0°E. An already-baked 128 ppd
half-metre level from USGS LOLA can also be recovered without downloading.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from _bootstrap import ROOT
from _striped_tiff import DATA_START, ROWS_PER_STRIP, write_int16_header

PDS_URL = (
    "https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/"
    "lrolol_1xxx/data/lola_gdr/cylindrical/img/ldem_128.img"
)
WIDTH, HEIGHT = 46080, 23040
DTYPE = np.dtype("<i2")


def convert(source: Path, target: Path, *, cached: bool = False) -> None:
    if cached:
        pixels = np.load(source, mmap_mode="r", allow_pickle=False)
        if pixels.shape != (HEIGHT, WIDTH) or pixels.dtype != DTYPE:
            raise ValueError("Expected a 46080×23040 signed half-metre cache level")
    else:
        if source.stat().st_size != HEIGHT * WIDTH * DTYPE.itemsize:
            raise ValueError("Unexpected PDS LDEM_128 file size")
        pixels = np.memmap(source, dtype=DTYPE, mode="r", shape=(HEIGHT, WIDTH))
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ldem-128-") as directory:
        staging = Path(directory) / "raster.tif"
        write_int16_header(staging, WIDTH, HEIGHT)
        with staging.open("r+b") as handle:
            handle.seek(DATA_START)
            for first in range(0, HEIGHT, ROWS_PER_STRIP):
                rows = pixels[first:first + ROWS_PER_STRIP]
                if not cached:
                    rows = np.roll(rows, WIDTH // 2, axis=1)
                handle.write(rows.tobytes())
        os.link(staging, target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--img", type=Path, help="reuse a downloaded PDS IMG")
    source.add_argument("--cached-level", type=Path, help="recover 128 ppd USGS LOLA L0.npy")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    name = "ldem_128_usgs.tif" if args.cached_level else "ldem_128.tif"
    target = args.output or ROOT / "kernels" / name
    if target.exists():
        parser.error(f"{target} already exists")
    if args.img or args.cached_level:
        convert(args.cached_level or args.img, target, cached=bool(args.cached_level))
    else:
        # Keep the original byte stream until the length-checked conversion succeeds.
        target.parent.mkdir(parents=True, exist_ok=True)
        download = target.with_name(target.stem + ".img.part")
        subprocess.run(["curl", "--fail", "--location", "--retry", "3",
                        "--continue-at", "-", "--output", str(download), PDS_URL], check=True)
        convert(download, target)
        download.unlink()
    print(target)


if __name__ == "__main__":
    main()
