#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Build a Kura RAM image from Drumlab 1.0.0-graduationday source."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import netboot


BUILD = """
import sys
sys.path.insert(0, 'tools')
import build
build.OUT.mkdir(exist_ok=True)
build.VERSION = '1.0.0-ram.2'
# The RAM build has no persistent first-run flag. GLO still opens the guide.
build.CFLAGS.append('-DLAB_NOQS')
build.APP_XIP = int(sys.argv[1], 0)
build.build_app()
"""


def build_ram_image(upstream):
    patch = netboot.ROOT / "patches/drumlab-1.0.0-ram.patch"
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "drumlab"
        shutil.copytree(upstream, source, ignore=shutil.ignore_patterns(".git", "build", "__pycache__"))
        subprocess.run(["patch", "--batch", "--forward", "-F", "0", "-p1", "-i", patch], cwd=source, check=True)
        env = {**os.environ, "APP_OPT": "-Oz", "JIELI_DOCKER": "0"}
        subprocess.run([sys.executable, "-c", BUILD, hex(netboot.LOAD)], cwd=source, env=env, check=True)
        return netboot.pack((source / "build/drumlab.bin").read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="checkout at v1.0.0-graduationday")
    parser.add_argument("output", type=Path, help="new KRB1 image")
    args = parser.parse_args()
    image = build_ram_image(args.source)
    with args.output.open("xb") as destination:
        destination.write(image)
    print(f"{args.output}: {len(image):,} B KRB1 image")


if __name__ == "__main__":
    main()
