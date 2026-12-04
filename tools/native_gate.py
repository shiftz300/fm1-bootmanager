#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Build the pinned native FWSC power-on gate for the resident installer."""

import argparse
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from build import PLATFORM, ROOT, tool

FIRMWARE = ROOT / "firmware"


def build(output):
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        entry, gate, linked = (
            work / name for name in ("entry.o", "gate.o", "gate.elf")
        )
        tool(
            "pi32v2/bin/clang",
            "-target",
            "pi32v2",
            "-c",
            FIRMWARE / "native_gate.S",
            "-o",
            entry,
        )
        tool(
            "pi32v2/bin/clang",
            "-target",
            "pi32v2",
            "-Oz",
            "-ffreestanding",
            "-fno-builtin",
            "-ffunction-sections",
            "-fdata-sections",
            f"-I{PLATFORM / 'hal'}",
            "-c",
            FIRMWARE / "native_gate.c",
            "-o",
            gate,
        )
        tool(
            "pi32v2/bin/ld",
            "--gc-sections",
            "-T",
            FIRMWARE / "native_gate.ld",
            entry,
            gate,
            "-o",
            linked,
        )
        tool(
            "common/bin/objcopy",
            "-j",
            ".text",
            "-O",
            "binary",
            linked,
            output.resolve(),
        )
        content = output.read_bytes()
        print(f"Native gate {len(content)} bytes, sha256 {sha256(content).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
