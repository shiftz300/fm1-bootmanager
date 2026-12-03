#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Measure the first visible LCD change caused by booting a local FM-1 image."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import struct
import tempfile

from build import APP, DIRECTORY, ENTRY_PREFIX, IMAGE_END

XIP_BASE = 0x02000000
FLASH_BYTES = 0x100000
APP_FLASH = 0x4000
FRAME_MS = 16
FRAME_HEADER = b"P6\n240 240\n255\n"
FRAME_BYTES = 240 * 240 * 3
BLACK = hashlib.sha256(bytes(FRAME_BYTES)).digest()


def read_frames(live, nor, work, shot, keys):
    (work / "work").mkdir(parents=True)
    flash = work / "nor.bin"
    flash.write_bytes(nor)
    empty = work / "empty.xip"
    empty.touch()
    args = [live, "--bin", empty, "--entry", f"{APP:#x}", "--flash", flash,
            "--usb", "--shot", str(shot), "--lcd-only", "--record", "-"]
    env = dict(os.environ, FM1_STRICT="1", FM1_BENCH_KEYS=keys)
    frames = []
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
            args, cwd=work, env=env, stdout=subprocess.PIPE, stderr=errors) as process:
        while header := process.stdout.read(len(FRAME_HEADER)):
            if header != FRAME_HEADER:
                process.kill()
                raise ValueError("unexpected fm1-live LCD recording")
            pixels = process.stdout.read(FRAME_BYTES)
            if len(pixels) != FRAME_BYTES:
                process.kill()
                raise ValueError("truncated fm1-live LCD recording")
            frames.append(hashlib.sha256(pixels).digest())
        if process.wait():
            errors.seek(0)
            raise ValueError(errors.read().decode(errors="replace"))
    if not frames:
        raise ValueError("fm1-live produced no LCD frames")
    return frames


def measure(live, image, shot, selection=None):
    with image.open("rb") as file:
        xip = file.read(IMAGE_END - XIP_BASE + 1)
    directory = DIRECTORY - XIP_BASE
    if len(xip) < directory + 16:
        raise ValueError("truncated fm1-bootmanager catalog")
    magic, _, _, default = struct.unpack_from("<4sIII", xip, directory)
    if (len(xip) > IMAGE_END - XIP_BASE or magic not in (b"FBL1", b"FBL2") or
            xip[APP - XIP_BASE:APP - XIP_BASE + len(ENTRY_PREFIX)] != ENTRY_PREFIX):
        raise ValueError("expected a current-layout fm1-bootmanager XIP image")
    if selection is None and not default:
        raise ValueError("choose --select-ms for a menu image or build it with --autoboot")
    if selection is not None and (default or not 600 <= selection < shot - 100):
        raise ValueError("--select-ms needs a menu image and a time between 600 ms and the end of the shot")

    nor = (b"\xff" * APP_FLASH + xip).ljust(FLASH_BYTES, b"\xff")
    first = selection if selection is not None else 0
    active = f"{selection}:3,{selection + 80}:3^" if selection is not None else ""
    reference = "" if selection is not None else "0:HOME,850:HOME^"
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        menu = set(read_frames(live, nor, root / "menu", min(shot, max(first + 500, 1500)), reference))
        actual = read_frames(live, nor, root / "boot", shot, active)

    streak = 0
    for i, frame in enumerate(actual):
        t = i * FRAME_MS
        if t >= first and frame != BLACK and frame not in menu:
            streak += 1
            if streak == 3:
                return (i - 2) * FRAME_MS - first
        else:
            streak = 0
    raise ValueError("no sustained LCD change within the recording window")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--live", required=True, type=Path, help="path to fm1-live")
    parser.add_argument("--shot-ms", type=int, default=15000)
    parser.add_argument("--select-ms", type=int, help="press SEL at this time for a menu image")
    args = parser.parse_args()
    if not 1500 <= args.shot_ms <= 120000:
        parser.error("--shot-ms must be between 1500 and 120000")
    try:
        duration = measure(args.live.resolve(), args.image, args.shot_ms, args.select_ms)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({"first_lcd_change_ms": duration, "frame_interval_ms": FRAME_MS,
                      "start": "app-entry" if args.select_ms is None else "sel",
                      "flash_bytes": FLASH_BYTES}))


if __name__ == "__main__":
    main()
