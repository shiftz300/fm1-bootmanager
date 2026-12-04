#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Repack the original SLOOP 3.4.4 RAM segment and rebuild its offline JLFS area."""

import argparse
import json
from binascii import crc_hqx, crc32
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import netboot as nb
import sloop3_boot as sloop

BANK = 0x45400
RUNTIME = nb.ROOT / "firmware/packed"


def filter_calls(data):
    data = bytearray(data)
    i = 0
    while i + 4 <= len(data):
        opcode, low = struct.unpack_from("<HH", data, i)
        if opcode & 0xFFC0 == 0xEA80:
            target = (((opcode & 63) << 16) + low + i // 2) & 0x3FFFFF
            struct.pack_into("<HH", data, i, 0xEA80 | target >> 16, target & 65535)
            i += 4
        else:
            i += 2
    return data


def compress(data, work, upkr):
    src, out = work / "input", work / "packed"
    src.write_bytes(filter_calls(data))
    subprocess.run(
        [upkr, "-9", "-p", "2", src, out], stdout=subprocess.DEVNULL, check=True
    )
    return out.read_bytes()


def compact(source, work, upkr, network=None):
    sloop.check_area(source)
    guest = sloop.unpack_ram(source[sloop.PACKED_START : sloop.PACKED_END])
    packed = compress(guest, work, upkr)
    net_blob = b""
    pair = b""
    net_header = ""
    if network:
        stage, pair = network
        net_dir = work / "wifi-pack"
        net_dir.mkdir()
        net_blob = compress(stage, net_dir, upkr)
        net_header = (
            f"#define KURA_SIZE {len(stage)}u\n#define KURA_PACKED {len(net_blob)}u\n"
            f"#define KURA_CRC {crc32(stage)}u\n"
        )
    (work / "packed_config.h").write_text(
        f"#define GUEST_CRC {crc32(guest)}u\n"
        f"#define PACKED_SIZE {len(packed)}u\n#define GUEST_SIZE {len(guest)}u\n"
        + net_header
    )
    # Use the original entry stub's full 736 bytes before spilling any helper
    # into the old packed segment. No mapped code or sample moves.
    front_code = "*(.text.boot_sloop) *(.text.upkr_bit) *(.text.upkr_integer)"
    if network:
        front_code += " *(.text.fm1__sr_word) *(.text.fm1__wait) *(.text.fm1__p33_xfer)"
    (work / "boot.ld").write_text(f"""ENTRY(_start)
SECTIONS {{
    . = {sloop.APP:#x};
    .front : {{ *(.text.entry) {front_code} }}
    ASSERT(. <= {sloop.XCODE_AT:#x}, "boot wrapper overlaps SLOOP XIP")
    . = {sloop.XIP_BASE + sloop.PACKED_START:#x};
    .extra : {{ *(.text*) *(.rodata*) . = ALIGN(4); packed_data = .; kura_stream = packed_data + {len(packed)}; pairing_record = (kura_stream + {len(net_blob)} + 3) & ~3; }}
    .data : {{ *(.data*) *(.sdata*) }}
    /* One HAL counter in the free low SRAM window of the APP1 ABI. */
    .early_bss 0x01c16800 (NOLOAD) : {{ *(.bss*) *(.sbss*) *(COMMON) }}
    ASSERT(SIZEOF(.early_bss) <= 4, "unexpected early SRAM use")
    ASSERT(SIZEOF(.data) == 0, "early entry requires writable globals")
    /DISCARD/ : {{ *(.comment) *(.note*) }}
}}""")
    for file in ("entry.S", "sloop.c"):
        nb.tool(
            "pi32v2/bin/clang",
            "-target",
            "pi32v2",
            "-Oz",
            "-ffreestanding",
            "-fno-builtin",
            "-ffunction-sections",
            "-I" + str(nb.PLATFORM / "hal"),
            "-I" + str(work),
            "-c",
            RUNTIME / file,
            "-o",
            work / (file + ".o"),
        )
    elf = work / "boot.elf"
    nb.tool(
        "pi32v2/bin/ld",
        "--gc-sections",
        "-T",
        work / "boot.ld",
        work / "entry.S.o",
        work / "sloop.c.o",
        "-o",
        elf,
    )

    def section(name):
        dest = work / name
        nb.tool("common/bin/objcopy", "-j", name, "-O", "binary", elf, dest)
        return dest.read_bytes()

    front, extra = section(".front"), section(".extra")
    body = extra + packed + net_blob
    if pair:
        body += bytes((-len(body)) % 4) + pair
    end = sloop.PACKED_START + len(body)
    if end > BANK:
        raise ValueError("Repacked firmware overlaps the factory sample bank")
    area = bytearray(source)
    area[0x120:0x400] = front.ljust(0x400 - 0x120, b"\xff")
    area[sloop.PACKED_START : BANK] = body.ljust(BANK - sloop.PACKED_START, b"\xff")
    data_crc = crc_hqx(area[0x120:], 0)
    for at in (0, 32):
        struct.pack_into("<H", area, at + 2, data_crc)
        struct.pack_into("<H", area, at, crc_hqx(area[at + 2 : at + 32], 0))
    return area, len(packed), len(front) + len(extra), end


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--upkr", default=os.environ.get("UPKR", "upkr"))
    parser.add_argument(
        "--installer",
        type=Path,
        help="embed a Wi-Fi fetch stage for this unpaired APP1",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="device-local JSON with Wi-Fi, Kura keys and device_key",
    )
    parser.add_argument("--dock", type=Path)
    parser.add_argument("--kura", type=Path)
    args = parser.parse_args()
    if any((args.installer, args.config, args.dock, args.kura)) and not all(
        (args.installer, args.config, args.dock, args.kura)
    ):
        parser.error(
            "--installer, --config, --dock and --kura must be supplied together"
        )
    with tempfile.TemporaryDirectory() as tmp:
        network = None
        if args.installer:
            from compact_stage import build_fetch, pairing

            pair = pairing(json.loads(args.config.read_text()))
            stage, name = build_fetch(
                Path(tmp) / "network",
                args.dock.resolve(),
                args.kura.resolve(),
                args.installer.read_bytes(),
            )
            print(
                f"Kura object {name}: publish the original {args.installer.name}; raw Wi-Fi stage {len(stage)} B"
            )
            network = stage, pair
        area, packed, code, end = compact(
            args.source.read_bytes(), Path(tmp), args.upkr, network
        )
    with os.fdopen(
        os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
    ) as out:
        out.write(area)
    print(
        f"RAM stream {packed} B; pi32v2 boot and decoder {code} B; "
        f"free area [0x{end:x}, 0x{BANK:x}) = {BANK - end} B"
    )
