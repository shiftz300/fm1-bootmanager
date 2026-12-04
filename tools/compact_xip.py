#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Make a private Kura companion area from an FM-1 single-bank XIP firmware."""

import argparse
from binascii import crc_hqx, crc32
from dataclasses import dataclass
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

import compact_sloop as compact
import compact_stage
import netboot as nb

XIP_BASE = 0x02000000
BOOT_BYTES = 0x4000
STAGE_LIMIT = 0x8000
STARTUP_CACHE = 0x01C50000


@dataclass(frozen=True)
class StartupCopy:
    source: int
    count: int
    references: tuple

    def patch(self, area):
        # Only redirect the physical copy. The remaining references describe
        # the original flash code boundary (including the core-1 descriptor).
        struct.pack_into("<I", area, self.references[0] + 2, STARTUP_CACHE)


def align(value, boundary=4):
    return (value + boundary - 1) & -boundary


def read_fwsc(source, work, key):
    path = work / "original.area"
    inspection = subprocess.run(
        [
            "bun",
            nb.ROOT / "tools/native-install/inspect_xip.mjs",
            source,
            path,
            hex(key),
        ],
        capture_output=True,
        text=True,
    )
    if inspection.returncode:
        raise ValueError(inspection.stderr.strip())
    report = json.loads(inspection.stdout)
    return path.read_bytes(), report["entries"], report["erasedTail"]


def placement(area, entries, erased_tail):
    root, app = entries[:2]
    if (
        root["name"] != "app_area_head"
        or root["attr"] != 0x83
        or app["name"] != "app.bin"
        or app["attr"] != 0x82
        or not XIP_BASE + app["addr"]
        <= root["addr"]
        < XIP_BASE + app["addr"] + app["len"]
        or not 0 < root["len"] <= len(area)
    ):
        raise ValueError("Invalid native XIP entry")
    for record in entries[1:]:
        at, size, attr = (record[k] for k in ("addr", "len", "attr"))
        if attr == 0x82 and 0x120 <= at < at + size <= root["len"]:
            continue
        if (
            record["name"] == "PRCT"
            and attr == 0x92
            and at == 0
            and size == len(area) + BOOT_BYTES
        ):
            continue
        if (
            attr in (0x12, 0x92)
            and len(area) + BOOT_BYTES <= at < at + size <= 0x100000
        ):
            continue
        raise ValueError(f"Unverified program or storage extent {record['name']}")
    first_end = app["addr"] + app["len"]
    used = len(area[app["addr"] : first_end].rstrip(b"\xff"))
    first_begin = min(align(app["addr"] + used), first_end)
    tail = min(align(max(root["len"], erased_tail), 32), len(area))
    for record in entries[2:]:
        if record["attr"] == 0x82 and record["addr"] < first_end:
            raise ValueError("A different application file overlaps app.bin")
    return first_begin, first_end, tail


def find_startup_copy(area, entry, end):
    """Handle the SDK startup shape that copies one terminal RAM image."""
    entry -= XIP_BASE
    signature = bytes.fromhex("c4ff0000c001c1ff")
    start = area.find(signature, entry, entry + 0x100)
    if start < 0 or area.find(signature, start + 2, entry + 0x100) >= 0:
        return None
    if area[start + 12 : start + 14] != b"\xc2\xff":
        return None
    if area[start + 18 : start + 28] != bytes.fromhex("a2a212031305c305f25c"):
        return None
    source = struct.unpack_from("<I", area, start + 8)[0] - XIP_BASE
    count = struct.unpack_from("<I", area, start + 14)[0]
    # Preserve any bytes after the copy image and leave room below retained SRAM.
    if not entry + 0x100 < source < source + count <= end or end - source - count > 32:
        return None
    if source % 4 or count % 4 or STARTUP_CACHE + count > 0x01C7FD50:
        return None
    refs = []
    for at in range(entry, source - 4, 2):
        if area[at + 1] != 0xFF or area[at] & 0xF0 != 0xC0:
            continue
        value = struct.unpack_from("<I", area, at + 2)[0] - XIP_BASE
        if source <= value < source + count:
            if value != source:
                return None
            refs.append(at)
    if len(refs) != 3 or refs[0] != start + 6 or refs[1] > entry + 0x100:
        return None
    if area[refs[1] : refs[1] + 2] != b"\xc1\xff" or area[
        refs[1] + 6 : refs[1] + 12
    ] != bytes.fromhex("c2ff00000000"):
        return None
    # The other reference sets the core-1 boot descriptor's first word.
    third = refs[2]
    if area[third : third + 2] not in (b"\xc5\xff", b"\xc6\xff"):
        return None
    if struct.unpack_from("<I", area, third + 10)[0] != entry + XIP_BASE:
        return None
    return StartupCopy(source, count, tuple(refs))


def build_gate(work, guest, begin, end, tail, stage, packed, startup, startup_packed):
    startup_config = ""
    if startup:
        startup_config = (
            f"#define STARTUP_CACHE {STARTUP_CACHE:#x}u\n"
            f"#define STARTUP_SIZE {len(startup)}u\n"
            f"#define STARTUP_PACKED {len(startup_packed)}u\n"
            f"#define STARTUP_CRC {crc32(startup)}u\n"
        )
    (work / "packed_config.h").write_text(
        f"#define NATIVE_ENTRY {guest:#x}u\n"
        f"#define KURA_SIZE {len(stage)}u\n"
        f"#define KURA_PACKED {len(packed)}u\n"
        f"#define KURA_CRC {crc32(stage)}u\n" + startup_config
    )
    (work / "gate.ld").write_text(f"""ENTRY(_start)
SECTIONS {{
    . = {XIP_BASE + begin:#x};
    .text : {{ *(.text.entry) *(.text*) *(.rodata*) . = ALIGN(4); }}
    pairing_record = .;
    startup_stream = pairing_record + 220;
    kura_stream = startup_stream + {len(startup_packed)};
    kura_extra = {XIP_BASE + tail:#x};
    kura_first_bytes = MIN({len(packed)}, {XIP_BASE + end:#x} - kura_stream);
    .data : {{ *(.data*) *(.sdata*) }}
    .early_bss 0x01c16800 (NOLOAD) : {{ *(.bss*) *(.sbss*) *(COMMON) }}
    ASSERT(SIZEOF(.early_bss) <= 4, "unexpected early SRAM use")
    ASSERT(SIZEOF(.data) == 0, "early entry requires writable globals")
    /DISCARD/ : {{ *(.comment) *(.note*) }}
}}
""")
    for filename in ("xip_gate.S", "xip_gate.c"):
        nb.tool(
            "pi32v2/bin/clang",
            "-target",
            "pi32v2",
            "-Oz",
            "-ffreestanding",
            "-fno-builtin",
            "-ffunction-sections",
            f"-I{nb.PLATFORM / 'hal'}",
            f"-I{work}",
            "-c",
            compact.RUNTIME / filename,
            "-o",
            work / (filename + ".o"),
        )
    elf, binary = work / "gate.elf", work / "gate.bin"
    nb.tool(
        "pi32v2/bin/ld",
        "--gc-sections",
        "-T",
        work / "gate.ld",
        work / "xip_gate.S.o",
        work / "xip_gate.c.o",
        "-o",
        elf,
    )
    nb.tool("common/bin/objcopy", "-j", ".text", "-O", "binary", elf, binary)
    return binary.read_bytes()


def update_checksums(area, entries):
    app = entries[1]
    struct.pack_into(
        "<H", area, 34, crc_hqx(area[app["addr"] : app["addr"] + app["len"]], 0)
    )
    struct.pack_into("<H", area, 32, crc_hqx(area[34:64], 0))
    struct.pack_into("<H", area, 2, crc_hqx(area[32 : entries[0]["len"]], 0))
    struct.pack_into("<H", area, 0, crc_hqx(area[2:32], 0))


def pack_area(area, entries, erased_tail, work, stage, packed, pair, upkr="upkr"):
    begin, end, tail = placement(area, entries, erased_tail)
    if (
        len(pair) != 220
        or not 0 < len(packed) <= STAGE_LIMIT
        or not 0 < len(stage) <= 0x10000
    ):
        raise ValueError("Invalid Wi-Fi stage layout")
    capacity = end - begin + len(area) - tail
    body = b""
    copy = None
    if capacity >= len(packed) + len(pair) and end - begin >= len(pair):
        gate = build_gate(
            work, entries[0]["addr"], begin, end, tail, stage, packed, b"", b""
        )
        if (
            len(gate) + len(pair) <= end - begin
            and len(gate) + len(pair) + len(packed) <= capacity
        ):
            body = gate + pair + packed
    if not body:
        copy = find_startup_copy(area, entries[0]["addr"], end)
        if not copy:
            raise ValueError(f"Insufficient erased program space: {capacity} B")
        startup = area[copy.source : copy.source + copy.count]
        startup_dir = work / "startup"
        startup_dir.mkdir()
        startup_packed = compact.compress(startup, startup_dir, upkr)
        begin = copy.source
        end = begin + copy.count
        capacity = end - begin + len(area) - tail
        gate = build_gate(
            work,
            entries[0]["addr"],
            begin,
            end,
            tail,
            stage,
            packed,
            startup,
            startup_packed,
        )
        # The restored native data must have a contiguous stream. Only the
        # Wi-Fi stream is allowed to continue beyond the last JLFS file.
        if len(gate) + len(pair) + len(startup_packed) > end - begin:
            raise ValueError("Compressed startup image and entry do not fit in app.bin")
        body = gate + pair + startup_packed + packed
    extra = max(0, len(body) - (end - begin))
    if extra > len(area) - tail:
        raise ValueError(
            f"Resident entry needs {len(body)} B; only {capacity} B available"
        )
    result = bytearray(area)
    if copy:
        copy.patch(result)
    result[begin : begin + len(body) - extra] = body[: len(body) - extra]
    if extra:
        result[tail : tail + extra] = body[-extra:]
    struct.pack_into("<I", result, 4, XIP_BASE + begin)
    update_checksums(result, entries)
    return result, len(body), capacity, extra


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--key", type=lambda value: int(value, 0), default=0x980F)
    for name in ("dock", "kura", "installer", "config"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--upkr", default=os.environ.get("UPKR", "upkr"))
    args = parser.parse_args()
    if not args.inspect and not all(
        (args.output, args.dock, args.kura, args.installer, args.config)
    ):
        parser.error(
            "Packing requires output, --dock, --kura, --installer and --config"
        )
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        area, entries, erased_tail = read_fwsc(args.source, work, args.key)
        begin, end, tail = placement(area, entries, erased_tail)
        print(f"Erased program suffix {end - begin} B, PRCT tail {len(area) - tail} B")
        candidate = find_startup_copy(area, entries[0]["addr"], end)
        if candidate:
            print(
                f"Verified startup copy {candidate.count} B at area offset {candidate.source:#x}"
            )
        if not args.inspect:
            config = json.loads(args.config.read_text())
            if config["device_key"] != args.key:
                raise ValueError("FWSC application key and pairing key differ")
            pair = compact_stage.pairing(config)
            stage, name = compact_stage.build_fetch(
                work / "network",
                args.dock.resolve(),
                args.kura.resolve(),
                args.installer.read_bytes(),
            )
            packed = compact.compress(stage, work, args.upkr)
            result, size, capacity, extra = pack_area(
                area, entries, erased_tail, work, stage, packed, pair, args.upkr
            )
            with os.fdopen(
                os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                stream.write(result)
            print(
                f"Packed components {size}/{capacity} B, using {extra} B after the last file"
            )
            print(f"Publish the unmodified installer APP1 to Kura as {name}")
