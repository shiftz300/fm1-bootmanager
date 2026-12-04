#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Prepare the SLOOP 3.4.4 hybrid XIP/Kura boot image and network objects."""

import argparse
from binascii import crc_hqx
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile

import netboot
from build import APP, ENTRY_PREFIX, tool

AREA_SHA256 = "8c6e4344ed76a22bca27de8ac4a51e4489d840eb33542c7a7a48f839232df828"
XIP_BASE = 0x02000000
XCODE_AT = 0x02000400
PACKED_START = 0x291C8
PACKED_END = 0x45248
LOADER_START = 0x0202A000
LOADER_END = XIP_BASE + PACKED_END
SLOOP_RAM = 0x01C30000
RAM_ENTRY = SLOOP_RAM - 32
IMAGE_OBJECT = "sloop3-344"
TITLE = "SLOOP 3.4.4"


def unpack_ram(packed):
    # The pinned release uses one raw LZ4 block preceded by the original
    # unpacked size and two integrity words. The release SHA covers all three.
    expected, = struct.unpack_from("<I", packed)
    at = 12
    result = bytearray()

    def length(initial):
        nonlocal at
        if initial != 15:
            return initial
        while True:
            extra = packed[at]
            at += 1
            initial += extra
            if extra != 255:
                return initial

    while len(result) < expected:
        token = packed[at]
        at += 1
        literal = length(token >> 4)
        result.extend(packed[at:at + literal])
        at += literal
        if len(result) == expected:
            return bytes(result)
        distance, = struct.unpack_from("<H", packed, at)
        at += 2
        match = length(token & 15) + 4
        if not 0 < distance <= len(result) or len(result) + match > expected:
            break
        for _ in range(match):
            result.append(result[-distance])
    raise ValueError("Invalid SLOOP RAM image")


def entry_stub(address, target, r0=None):
    with tempfile.TemporaryDirectory() as tmp:
        source, obj, elf, binary = (Path(tmp) / name for name in ("entry.S", "entry.o", "entry.elf", "entry.bin"))
        argument = f"    r0 = {r0}\n" if r0 is not None else ""
        source.write_text(".section .text\n.globl _start\n_start:\n"
                          "    goto 1f\n    rts\n1:\n"
                          f"{argument}    r1 = {target:#x}\n    goto r1\n")
        tool("pi32v2/bin/clang", "-target", "pi32v2", "-c", source, "-o", obj)
        tool("pi32v2/bin/ld", "-e", "_start", f"-Ttext={address:#x}", obj, "-o", elf)
        tool("common/bin/objcopy", "-j", ".text", "-O", "binary", elf, binary)
        return binary.read_bytes()


def check_area(original):
    if hashlib.sha256(original).hexdigest() != AREA_SHA256:
        raise ValueError("Expected the original SLOOP 3.4.4 .area release")


def pack_ram_image(original):
    check_area(original)
    ram = unpack_ram(original[PACKED_START:PACKED_END])
    entry = entry_stub(RAM_ENTRY, SLOOP_RAM, 60)
    if len(entry) > SLOOP_RAM - RAM_ENTRY or not entry.startswith(ENTRY_PREFIX):
        raise ValueError("Invalid SLOOP RAM entry stub")
    body = entry.ljust(SLOOP_RAM - RAM_ENTRY, b"\0") + ram
    image = netboot.HEADER.pack(b"KRB1", netboot.BOARD, RAM_ENTRY, RAM_ENTRY, len(body),
                                netboot.ABI, hashlib.sha256(body).digest(), 0, 0) + body
    netboot.inspect(image)
    return image


def pack_shared_image(original):
    """Apply the verified 3.4.4 relink delta to upstream's RAM code and XIP text."""
    check_area(original)
    ram = unpack_ram(original[PACKED_START:PACKED_END])
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "code.bin"
        path.write_bytes(ram + original[XCODE_AT-XIP_BASE:PACKED_START])
        subprocess.run(["git", "apply", "--binary", netboot.ROOT / "patches/sloop3-344-shared.patch"],
                       cwd=temp, check=True)
        code = path.read_bytes()
    if hashlib.sha256(code).hexdigest() != "819a133b0fc13be0bc8578b7a12c6738ab35fc60100ec011b40252d526cc83b0":
        raise ValueError("Shared-slot relocation checksum mismatch")
    # Same RAM entry stub as pack_ram_image: r0=60, jump to 0x01c30000.
    entry = bytes.fromhex("04818000483cc1ff0000c301d100").ljust(32, b"\0")
    body = entry + code[:len(ram)]
    header = netboot.HEADER.pack(b"KRB1", netboot.BOARD, RAM_ENTRY, RAM_ENTRY, len(body),
                                 netboot.ABI, hashlib.sha256(body).digest(), 0, 0)
    def pages(data):
        return data + b"\xff" * (-len(data) % netboot.SECTOR)
    return netboot.pack_shared(header + body, [
        (netboot.SLOT_LO, pages(code[len(ram):])),
        (0x49000, pages(b"\xff" * 0x400 + original[0x45400:])),
    ])


def build_hybrid_area(original, config, dock, kura, catalog, local_emu=False):
    check_area(original)
    mailbox = None
    with tempfile.TemporaryDirectory() as tmp:
        original_out, netboot.OUT = netboot.OUT, Path(tmp)
        try:
            loader = netboot.build_launcher(None, catalog, config, dock, kura, local_emu,
                                            xip_region=(LOADER_START, LOADER_END, XCODE_AT))
            overlay = loader.read_bytes()[LOADER_START - XIP_BASE:]
            if local_emu:
                elf = netboot.OUT / "loader-local/app.elf"
                symbols = tool("common/bin/objdump", "-t", elf, capture=True)
                mailbox = next((row.split()[0] for row in symbols.splitlines() if row.endswith(" nb_local_emu")), None)
                if mailbox is None:
                    raise ValueError("Emulator loader lacks its Kura mailbox")
        finally:
            netboot.OUT = original_out
    start = LOADER_START - XIP_BASE
    if not PACKED_START <= start < start + len(overlay) <= PACKED_END:
        raise ValueError("Boot manager overlaps retained SLOOP flash data")

    area = bytearray(original)
    entry = entry_stub(APP, LOADER_START)
    area[APP - XIP_BASE:APP - XIP_BASE + len(entry)] = entry
    area[start:start + len(overlay)] = overlay
    # Keep the two JLFS records valid for the same plaintext NOR layout.
    crc = crc_hqx(area[APP - XIP_BASE:], 0)
    for record in (0, 32):
        struct.pack_into("<H", area, record + 2, crc)
        struct.pack_into("<H", area, record, crc_hqx(area[record + 2:record + 32], 0))
    return area, mailbox, len(overlay)


def prepare(original, output, config, dock, kura, catalog, local_emu=False):
    image = pack_ram_image(original)
    manifest = netboot.inspect(image)
    key = netboot.read_key(json.loads(config.read_text())["catalog_key"], "Catalog key")
    catalog_bytes = netboot.pack_catalog([(TITLE, IMAGE_OBJECT, manifest)], key)
    area, mailbox, overlay_size = build_hybrid_area(original, config, dock, kura, catalog, local_emu)

    output.mkdir(parents=True, exist_ok=True)
    # The Wi-Fi profile embeds connection credentials, like the normal launcher.
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as staged:
        staged.write(area)
    Path(staged.name).replace(output / "sloop3-hybrid.area")
    (output / IMAGE_OBJECT).write_bytes(image)
    (output / catalog).write_bytes(catalog_bytes)
    if mailbox:
        (output / "mailbox").write_text(mailbox + "\n")
    print(f"{output}: {len(image):,} B network image, {overlay_size:,} B boot manager")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--dock", type=Path, required=True)
    parser.add_argument("--kura", type=Path, required=True)
    parser.add_argument("--catalog", default="fm1-sloop3")
    parser.add_argument("--local-emu", action="store_true")
    args = parser.parse_args()
    try:
        catalog = netboot.object_name(args.catalog)
        if catalog == IMAGE_OBJECT or (args.local_emu and catalog == "mailbox"):
            raise ValueError("Catalog and firmware must have distinct object names")
        prepare(args.area.read_bytes(), args.output, args.config, args.dock.resolve(),
                args.kura.resolve(), catalog, args.local_emu)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
