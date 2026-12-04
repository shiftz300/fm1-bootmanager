#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Exercise the boot manager with two independent FM-1 binaries."""
import argparse
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from build import APP, DIRECTORY, ENTRY_PREFIX, ROW, assemble

XIP_BASE = 0x02000000
MARKER = 0x7FD30
REQUEST_MAGIC = 0x7FD48


def run(live, image, directory, keys):
    wd = directory / str(len(list(directory.iterdir())))
    (wd / "work").mkdir(parents=True)
    ram = wd / "ram.bin"
    result = subprocess.run(
        [live, "--bin", image, "--shot", "3900", "--lcd-only"], cwd=wd,
        env=dict(os.environ, FM1_BENCH_KEYS=keys, FM1_DUMPRAM=str(ram)),
        check=True, text=True, capture_output=True,
    )
    if "fault" in result.stderr.lower():
        raise RuntimeError(result.stderr)
    data = ram.read_bytes()
    assert struct.unpack_from("<I", data, REQUEST_MAGIC)[0] == 0, "unconsumed boot request"
    return struct.unpack_from("<I", data, MARKER)[0], struct.unpack_from("<I", data, REQUEST_MAGIC + 4)[0]


def exercise(live, image, directory):
    assert run(live, image, directory, "") == (0x464D3101, 0xB0070000)
    chord = "0:8,0:6,160:8^,160:6^"
    select = f"{chord},1000:3,1080:3^"
    assert run(live, image, directory, chord) == (0, 0)
    assert run(live, image, directory, select) == (0x464D3101, 0xB0070000)
    assert run(live, image, directory, f"{chord},900:e0:+1,1000:3,1080:3^") == (0x464D3102, 0xB0070001)
    assert run(live, image, directory, f"{select},1100:8,1100:6,1770:8^,1770:6^")[1] == 0
    # Returning through HOME may retain the old example marker in the diagnostic area.
    assert run(live, image, directory, f"{select},2400:8,2550:8^")[1] == 0

    corrupted = bytearray(image.read_bytes())
    catalog = DIRECTORY - XIP_BASE
    _, address, size, _, _ = ROW.unpack_from(corrupted, catalog + 16)
    assert size > 32
    corrupted[address - XIP_BASE + 32] ^= 1
    bad = directory / "corrupt.bin"
    bad.write_bytes(corrupted)
    assert run(live, bad, directory, select) == (0, 0xBAD00001)
    corrupted[catalog + 16] ^= 1
    bad.write_bytes(corrupted)
    assert run(live, bad, directory, select) == (0, 0)
    original = image.read_bytes()
    _, count, _, _ = struct.unpack_from("<4sIII", original, catalog)
    entries = []
    for i in range(count):
        name, address, size, _, icon = ROW.unpack_from(original, catalog + 16 + i * ROW.size)
        offset = address - XIP_BASE
        entries.append((name.rstrip(b"\0").decode("ascii"), address, icon, original[offset:offset + size]))
    autoboot = directory / "autoboot.bin"
    manager = original[APP - XIP_BASE:catalog]
    legacy = directory / "legacy.bin"
    legacy.write_bytes(original[:APP - XIP_BASE] + assemble(manager, entries, version2=False))
    assert run(live, legacy, directory, select) == (0x464D3101, 0xB0070000)
    bootable = original[:APP - XIP_BASE] + assemble(manager, entries, "Grid Test")
    autoboot.write_bytes(bootable)
    assert run(live, autoboot, directory, "") == (0x464D3102, 0xB0070001)
    assert run(live, autoboot, directory, chord) == (0, 0)
    assert run(live, autoboot, directory, "1600:HOME,1810:HOME^")[1] == 0
    corrupted = bytearray(bootable)
    corrupted[catalog + 12] ^= 1
    autoboot.write_bytes(corrupted)
    assert run(live, autoboot, directory, "") == (0, 0)
    corrupted = bytearray(bootable)
    corrupted[entries[1][1] - XIP_BASE + 32] ^= 1
    autoboot.write_bytes(corrupted)
    assert run(live, autoboot, directory, "") == (0, 0xBAD00001)
    # The standard startup prefix jumps over its RTS to byte 4. A second
    # RTS there makes a standalone test entry that returns immediately.
    payload = (ENTRY_PREFIX + ENTRY_PREFIX[2:]).ljust(32, b"\xff")
    autoboot.write_bytes(original[:APP - XIP_BASE] +
                         assemble(manager, [("Returns", entries[0][1], 0, payload)], "Returns"))
    assert run(live, autoboot, directory, "") == (0, 0xBAD00003)
    print("PASS: two binaries, offline autoboot, recovery, corrupt image and catalog")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("live", type=Path, help="fm1-live executable")
    parser.add_argument("--image", type=Path, default=ROOT / "build/fm1-bootmanager_xip.bin")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        exercise(args.live.resolve(), args.image.resolve(), Path(temp))
