#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Test a relocated XIP entry and two-extent companion on the FM-1 emulator."""

import argparse
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import compact_sloop
import compact_stage
import compact_xip


def run(work, args):
    stage, _ = compact_stage.build_fetch(
        work / "wifi", args.dock, args.kura, args.installer.read_bytes()
    )
    packed = compact_sloop.compress(stage, work, args.upkr)
    pair = compact_stage.pairing(
        dict(
            host="192.0.2.1",
            port=9042,
            ssid="emulator",
            password="test-pass",
            object_key="01" * 32,
            catalog_key="02" * 32,
            device_key=0x980F,
        )
    )
    driver = work / "driver"
    driver.mkdir()
    shutil.copy(ROOT / "tools/fm1_emu_hardware.rs", driver)
    shutil.copy(ROOT / "tests/resident_gate_emu.rs", driver / "main.rs")
    source = json.dumps(str(args.emu_source / "crates/fm1-soc"))
    (driver / "Cargo.toml").write_text(
        '[package]\nname="check-xip-gate"\nversion="0.1.0"\nedition="2021"\n'
        '[[bin]]\nname="check"\npath="main.rs"\n[dependencies]\n'
        f"fm1-soc={{path={source}}}\n"
    )
    subprocess.run(["cargo", "build", "--offline", "--release"], cwd=driver, check=True)
    stage_file = work / "radio.bin"
    stage_file.write_bytes(stage)
    for index, firmware in enumerate(args.firmware):
        case_dir = work / f"case-{index}"
        case_dir.mkdir()
        check_firmware(
            case_dir, args, firmware, driver, stage_file, stage, packed, pair
        )


def check_firmware(work, args, stock, driver, stage_file, stage, packed, pair):
    area, entries, tail = compact_xip.read_fwsc(stock, work, 0x980F)
    begin, end, tail = compact_xip.placement(area, entries, tail)
    copy = compact_xip.find_startup_copy(area, entries[0]["addr"], end)
    result, used, _, extra = compact_xip.pack_area(
        area, entries, tail, work, stage, packed, pair, args.upkr
    )
    assert len(area) == len(result)
    expected_ram = "-"
    expected = bytearray(area)
    if copy:
        begin, end = copy.source, copy.source + copy.count
        copy.patch(expected)
        cache = work / "original-ram.bin"
        cache.write_bytes(area[begin:end])
        expected_ram = cache
    else:
        assert extra > 0, "test input must exercise the secondary extent"
    assert result[64:begin] == expected[64:begin]
    assert result[end:tail] == expected[end:tail]
    assert result[tail + extra :] == expected[tail + extra :]
    pairing = compact_xip.XIP_BASE + result.index(pair)
    guest = entries[0]["addr"]

    original = subprocess.check_output(
        [
            driver / "target/release/check",
            stock,
            stage_file,
            "stock",
            f"{guest:x}",
            f"{guest:x}",
            "01c20000",
            f"{pairing:x}",
            "-",
        ],
        text=True,
        timeout=150,
    )
    baseline = int(original.split("audio peak ")[1].split()[0])

    def check(plaintext, modes):
        path, firmware = work / "converted.area", work / "converted.fwsc"
        path.write_bytes(plaintext)
        entry = subprocess.check_output(
            [
                "bun",
                ROOT / "tests/packed_xip_fixture.mjs",
                stock,
                path,
                firmware,
                "0x980f",
            ],
            text=True,
        ).strip()
        assert int(entry, 16) == struct.unpack_from("<I", plaintext, 4)[0]
        for mode in modes:
            output = subprocess.check_output(
                [
                    driver / "target/release/check",
                    firmware,
                    stage_file,
                    mode,
                    entry,
                    f"{guest:x}",
                    "01c20000",
                    f"{pairing:x}",
                    expected_ram,
                    stock,
                    f"{len(area)+0x4000:x}",
                ],
                text=True,
                timeout=150,
            )
            print(output, end="")
            if mode == "normal":
                peak = int(output.split("audio peak ")[1].split()[0])
                assert peak > 100 or baseline <= 100, (
                    "modified image lost detectable audio"
                )

    check(result, ("normal", "home", "edit", "combo"))
    # Corrupt a Wi-Fi byte and keep the JLFS CRC valid. The gate must
    # reject it and continue to the original firmware.
    at = tail + extra - 1 if extra else begin + used - 1
    result[at] ^= 0x10
    compact_xip.update_checksums(result, entries)
    check(result, ("reject",))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, nargs="+")
    for name in ("dock", "kura", "installer", "emu-source"):
        parser.add_argument(
            "--" + name, type=lambda path: Path(path).resolve(), required=True
        )
    parser.add_argument("--upkr", default="upkr")
    with TemporaryDirectory() as folder:
        run(Path(folder), parser.parse_args())
