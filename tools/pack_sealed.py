#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Prepare Kura objects directly from original FM-1 firmware files."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import compact_sloop
import compact_stage
import compact_xip
from netboot import ROOT, pack_catalog, pack_icon, read_key, rf_calibration_copy

CATALOG = "fm1-sealed"
HEADER = 80


def companion(source, work, stage, packed, pair, upkr, device_key):
    if source.suffix.lower() == ".fwsc":
        area, entries, tail = compact_xip.read_fwsc(source, work, device_key)
        result, _, _, _ = compact_xip.pack_area(
            area, entries, tail, work, stage, packed, pair, upkr
        )
    elif source.suffix.lower() == ".area":
        result, _, _, _ = compact_sloop.compact(
            source.read_bytes(), work, upkr, (stage, pair)
        )
    else:
        raise ValueError("Expected an original FM-1 FWSC or SLOOP .area file")
    return result


def pack(args):
    values = json.loads(args.config.read_text())
    pair = compact_stage.pairing(values)
    key = read_key(values["catalog_key"], "catalog key")
    if args.output.exists() or args.initial and args.initial.exists():
        raise ValueError("Choose a new output directory and initial area file")
    covers = {}
    for description in args.cover:
        title, separator, filename = description.partition("=")
        if not separator or not filename or title in covers:
            raise ValueError("Provide at most one Title=/path/to/cover per firmware")
        covers[title] = Path(filename)
    calibration = rf_calibration_copy(values)
    installer = args.installer.read_bytes()
    if calibration is not None and installer.count(calibration) != 1:
        raise ValueError("Build the native installer with this configuration using --radio-config")
    if b"fm1-sealed\0" not in installer:
        raise ValueError("Build the APP1 with --native --sealed")
    rows = []
    initial = None
    with TemporaryDirectory(dir=args.output.resolve().parent, prefix=".fm1-sealed-") as temp:
        work = Path(temp)
        publish = work / "objects"
        publish.mkdir()
        stage, installer_name = compact_stage.build_fetch(
            work / "radio", args.dock, args.kura, installer, calibration
        )
        (publish / installer_name).write_bytes(installer)
        packed = compact_sloop.compress(stage, work, args.upkr)
        for index, description in enumerate(args.firmware):
            title, separator, source = description.partition("=")
            if (
                not separator
                or not 0 < len(title) < 24
                or not all(" " <= c <= "~" for c in title)
            ):
                raise ValueError(
                    "Each item needs a 1–23 character ASCII title and firmware filename"
                )
            if title in {row[0] for row in rows}:
                raise ValueError("Firmware titles must be distinct")
            source = Path(source)
            slot = work / str(index)
            slot.mkdir()
            result = companion(
                source, slot, stage, packed, pair, args.upkr, values["device_key"]
            )
            if index == 0 and args.initial:
                initial = result
            private_area = slot / "private.area"
            private_area.write_bytes(result)
            staged = slot / "sealed"
            subprocess.run(
                [
                    "bun",
                    ROOT / "tools/native-install/sealed_cli.mjs",
                    "seal",
                    args.config,
                    private_area,
                    staged,
                ],
                check=True,
            )
            digest = sha256(staged.read_bytes()[:HEADER]).digest()
            name = "fm1i-" + digest.hex()[:24]
            staged.replace(publish / name)
            if title in covers:
                (publish / ("fm1c-" + name[5:])).write_bytes(
                    pack_icon(covers.pop(title), digest, key)
                )
            rows.append((title, name, digest))
        if covers:
            raise ValueError("Cover titles must match the firmware list")
        (publish / CATALOG).write_bytes(pack_catalog(rows, key))
        if args.initial:
            with os.fdopen(
                os.open(args.initial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                stream.write(initial)
        publish.rename(args.output)
    print(f"{len(rows)} sealed images. Publish the {CATALOG} object last.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("firmware", nargs="+", help="Title=/path/to/original.fwsc")
    for name in ("dock", "kura", "installer"):
        parser.add_argument(
            "--" + name, type=lambda value: Path(value).resolve(), required=True
        )
    parser.add_argument(
        "--initial", type=Path, help="private .area for initial USB provisioning"
    )
    parser.add_argument(
        "--cover", action="append", default=[], help="optional Title=/path/to/cover.png"
    )
    parser.add_argument("--upkr", default=os.environ.get("UPKR", "upkr"))
    try:
        pack(parser.parse_args())
    except ValueError as error:
        parser.error(str(error))
