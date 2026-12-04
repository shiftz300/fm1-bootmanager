#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Rebuild the packed SLOOP and run its pi32v2 interpreter regression."""

import argparse
from binascii import crc_hqx
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import compact_sloop as pack
import compact_stage
import sloop3_boot as sloop


def verify_layout(stock, area, free_start):
    assert len(area) == len(stock)
    assert area[0x400 : sloop.PACKED_START] == stock[0x400 : sloop.PACKED_START]
    assert area[pack.BANK :] == stock[pack.BANK :]
    assert area[free_start : pack.BANK] == b"\xff" * (pack.BANK - free_start)
    for header in (0, 32):
        assert area[header : header + 2] == crc_hqx(
            area[header + 2 : header + 32], 0
        ).to_bytes(2, "little")
        assert area[header + 2 : header + 4] == crc_hqx(area[0x120:], 0).to_bytes(
            2, "little"
        )


def run(args, work):
    cargo = work / "driver"
    cargo.mkdir()
    shutil.copy(ROOT / "tests/compact_sloop_emu.rs", cargo / "main.rs")
    shutil.copy(ROOT / "tools/fm1_emu_hardware.rs", cargo)
    dep = json.dumps(str(args.emu_source.resolve() / "crates/fm1-soc"))
    (cargo / "Cargo.toml").write_text(
        '[package]\nname="packed-test"\nversion="0.1.0"\nedition="2021"\n'
        '[[bin]]\nname="check"\npath="main.rs"\n[dependencies]\n'
        + f"fm1-soc={{path={dep}}}\n"
    )
    subprocess.run(["cargo", "build", "--offline", "--release"], cwd=cargo, check=True)
    stock = args.source.read_bytes()
    sloop.check_area(stock)
    guest = work / "guest.bin"
    guest.write_bytes(sloop.unpack_ram(stock[sloop.PACKED_START : sloop.PACKED_END]))

    def boot(area, expected, route, label):
        save = work / (label + ".saves")
        subprocess.run(
            [cargo / "target/release/check", area, expected, save, route],
            check=True,
            timeout=240,
        )
        if save.exists():
            return save.read_bytes()

    original_save = boot(args.source, guest, "normal", "original")

    def build(name, network=None):
        out = work / name
        out.mkdir()
        area, _, _, end = pack.compact(stock, out, args.upkr, network)
        verify_layout(stock, area, end)
        image = out / "sloop.area"
        image.write_bytes(area)
        return image, area, end

    image, area, end = build("offline")
    assert boot(image, guest, "normal", "packed") == original_save
    area[end - 4096 : end - 4080] = bytes(16)
    damaged = work / "damaged.area"
    damaged.write_bytes(area)
    boot(damaged, guest, "reject", "damaged")

    if args.installer:
        stage, _ = compact_stage.build_fetch(
            work / "radio",
            args.dock.resolve(),
            args.kura.resolve(),
            args.installer.read_bytes(),
        )
        stage_path = work / "radio.bin"
        stage_path.write_bytes(stage)
        test_pair = compact_stage.pairing(
            dict(
                host="192.0.2.1",
                port=9042,
                ssid="test",
                password="test-pass",
                object_key="01" * 32,
                catalog_key="02" * 32,
                device_key=0x2519,
            )
        )
        image, _, _ = build("paired", (stage, test_pair))
        for route in ("normal", "home", "edit"):
            assert boot(image, guest, route, route) == original_save
        boot(image, stage_path, "combo", "wifi")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--emu-source", type=Path, required=True)
    parser.add_argument("--upkr", default=os.environ.get("UPKR", "upkr"))
    for option in ("installer", "dock", "kura"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    if any((args.installer, args.dock, args.kura)) and not all(
        (args.installer, args.dock, args.kura)
    ):
        parser.error("Supply --installer, --dock and --kura together")
    with tempfile.TemporaryDirectory() as temp:
        run(args, Path(temp))
