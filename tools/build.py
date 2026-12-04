#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Build an emulator image with a local catalog of independent FM-1 applications."""

import argparse
import os
from pathlib import Path
import re
import struct
import subprocess
import zlib

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "platform" / "firmware"
OUTPUT = ROOT / "build"
APP = 0x02000120
DIRECTORY = 0x02005000
IMAGE_MIN = 0x02006000
IMAGE_END = 0x0208D000
MAX_IMAGES = 64
ROW = struct.Struct("<24sIIII")
ENTRY_PREFIX = bytes.fromhex("04818000")



def tool(executable, *args, capture=False):
    tc = os.environ.get("JIELI_TOOLCHAIN")
    if not tc:
        raise ValueError("Set JIELI_TOOLCHAIN to a pi32v2 toolchain with common/bin/objcopy.")
    return subprocess.run([Path(tc) / executable, *args], cwd=ROOT, text=True,
                          check=True, stdout=subprocess.PIPE if capture else None).stdout


def compile_app(name, source, address, end, define=(), optimization="-Os"):
    out = OUTPUT / name
    out.mkdir(parents=True, exist_ok=True)
    flags = [optimization, "-ffunction-sections", "-fdata-sections", "-fno-builtin",
             "-Wno-unused-function", "-DFL_RANGE_OK(off,n)=0", *[f"-I{PLATFORM / p}" for p in ("src", "hal", "gen")]]
    objects = []
    for path in [PLATFORM / "crt0.S", *[PLATFORM / "hal" / (stem + ".S")
                 for stem in ("fm1_vec", "fm1_isr", "fm1_cpu1")], ROOT / source]:
        dest = out / (path.stem + ".o")
        tool("pi32v2/bin/clang", "-target", "pi32v2", *flags, *define, "-c", path, "-o", dest)
        objects.append(dest)
    script = (PLATFORM / "app.ld").read_text()
    script, count = re.subn(r"(XIP +\(rx\) +: +ORIGIN = )0x[0-9A-Fa-f]+, LENGTH = 0x[0-9A-Fa-f]+",
                            rf"\g<1>{address:#x}, LENGTH = {end - address:#x}", script)
    if count != 1:
        raise ValueError("Unexpected platform linker script layout")
    script = script.replace("LENGTH = 0x3D40", "LENGTH = 0x3D30")
    script = script.replace("}\nSECTIONS", "    MAIL (rw) : ORIGIN = 0x01C7FD30, LENGTH = 0x20\n}\nSECTIONS")
    script = script.replace("    /DISCARD/",
                            """    .example_marker 0x01C7FD30 (NOLOAD) : { KEEP(*(.example_marker)) } > MAIL
    .boot_request 0x01C7FD40 (NOLOAD) : { KEEP(*(.boot_request)) } > MAIL
    /DISCARD/""")
    (out / "app.ld").write_text(script)
    elf = out / f"{name}.elf"
    tool("pi32v2/bin/ld", "--gc-sections", "-e", "_start", "-T", out / "app.ld", *objects, "-o", elf)
    return elf


def load_image(elf, target, end=IMAGE_END):
    header = elf.read_bytes()[:52]
    if len(header) != 52 or header[:7] != b"\x7fELF\x01\x01\x01":
        raise ValueError(f"{elf} is not a little-endian 32-bit ELF")
    kind, machine, version, address = struct.unpack_from("<HHII", header, 16)
    if (kind, machine, version) != (2, 241, 1):
        raise ValueError(f"{elf} must be a pi32v2 executable")
    if address != target:
        raise ValueError(f"{elf} entry is {address:#010x}, expected {target:#010x}")
    # Serialize only initialized sections in their LMA order.
    sections = (".text", ".ram_text", ".c1_text", ".data")
    headers = tool("common/bin/objdump", "-h", elf, capture=True)
    installed = {}
    for ln in headers.splitlines():
        fields = ln.split()
        if len(fields) in (5, 6) and fields[0].isdigit() and fields[-1] in ("TEXT", "DATA"):
            if fields[1] not in sections:
                raise ValueError(f"{elf}: unsupported initialized section {fields[1]}")
            # llvm-objdump omits the LMA column when it matches the VMA for every section.
            installed[fields[1]] = (int(fields[2], 16), int(fields[-2], 16))
    image = bytearray()
    for section in sections:
        size, load = installed.get(section, (0, 0))
        if not size:
            continue
        offset = load - address
        if offset < len(image) or offset + size > end - address:
            raise ValueError(f"{elf}: invalid {section} load address")
        dest = elf.with_suffix(".section.bin")
        tool("common/bin/objcopy", "-O", "binary", "-j", section, elf, dest)
        image.extend(b"\xff" * (offset - len(image)))
        image.extend(dest.read_bytes())
        dest.unlink()
    image.extend(b"\xff" * (-len(image) % 4))
    if len(image) < 32 or not image.startswith(ENTRY_PREFIX):
        raise ValueError(f"{elf}: missing executable image")
    return bytes(image)


def assemble(manager, images, autoboot=None, *, version2=True):
    if len(images) > MAX_IMAGES:
        raise ValueError("Too many firmware entries")
    if len(manager) > DIRECTORY - APP:
        raise ValueError("Boot manager overlaps its catalog")
    rows, stored = bytearray(), bytearray()
    end = IMAGE_MIN
    names = set()
    boot = 0
    for index, (name, address, icon, payload) in enumerate(sorted(images, key=lambda e: e[1]), 1):
        if name == autoboot:
            boot = index
        encoded = name.encode("ascii")
        if not 1 <= len(encoded) <= 23 or not all(32 <= b <= 126 for b in encoded) or name in names:
            raise ValueError(f"Invalid or duplicate firmware name: {name!r}")
        if address < end or address % 4096 or not 32 <= len(payload) <= IMAGE_END - address or len(payload) % 4:
            raise ValueError(f"{name}: image is unaligned, overlaps another image or exceeds flash")
        if not payload.startswith(ENTRY_PREFIX):
            raise ValueError(f"{name}: expected a standalone FM-1 startup prologue")
        if not 0 <= icon <= 3:
            raise ValueError(f"{name}: invalid icon")
        names.add(name)
        rows.extend(ROW.pack(encoded, address, len(payload), zlib.crc32(payload), icon))
        stored.extend(b"\xff" * (address - end))
        stored.extend(payload)
        end = address + len(payload)
    if autoboot is not None and not boot:
        raise ValueError(f"No firmware named {autoboot!r} for automatic boot")
    if version2:
        checksum = zlib.crc32(struct.pack("<I", boot) + rows)
        catalog = struct.pack("<4sIII", b"FBL2", len(images), checksum, boot) + rows
    else:
        if boot:
            raise ValueError("Rebuild the boot manager before enabling automatic boot")
        catalog = struct.pack("<4sIII", b"FBL1", len(images), zlib.crc32(rows), 0) + rows
    layout = manager.ljust(DIRECTORY - APP, b"\xff")
    return layout + (catalog.ljust(IMAGE_MIN - DIRECTORY, b"\xff") + stored if images else catalog)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--autoboot", metavar="NAME", help="boot this firmware automatically at power-on")
    parser.add_argument("--demo", action="store_true", help="add two example standalone applications")
    parser.add_argument("--image", action="append", nargs=3, metavar=("NAME", "XIP", "ELF"), default=[],
                        help="add an application that has been linked for the given XIP address")
    parser.add_argument("--bin", action="append", nargs=3, metavar=("NAME", "XIP", "BIN"), default=[],
                        help="add a raw bin already linked for the explicitly declared XIP address")
    args = parser.parse_args()
    try:
        elf = compile_app("manager", "firmware/manager.c", APP, DIRECTORY, optimization="-Oz")
        manager = load_image(elf, APP)
        images = []
        if args.demo:
            for i, (title, address, limit) in enumerate([
                ("Wave Test", 0x02020000, 0x02040000),
                ("Grid Test", 0x02040000, IMAGE_END),
            ]):
                snake = title.lower().replace(" ", "-")
                elf = compile_app(snake, "examples/hello.c", address, limit,
                                  [f'-DEXAMPLE_NAME="{title}"', f"-DEXAMPLE_ID={i + 1}"])
                payload = load_image(elf, address)
                (OUTPUT / f"{snake}.bin").write_bytes(payload)
                images.append((title, address, i, payload))
        for name, place, path in args.image:
            address = int(place, 0)
            if not IMAGE_MIN <= address < IMAGE_END:
                raise ValueError("Target XIP address lies outside the application area")
            images.append((name, address, 0, load_image(Path(path), address)))
        for name, place, path in args.bin:
            images.append((name, int(place, 0), 0, Path(path).read_bytes()))
        default = args.autoboot if args.autoboot is not None else (images[0][0] if images else None)
        image = assemble(manager, images, default)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"build: {exc}\n")
    xip = OUTPUT / "fm1-bootmanager_xip.bin"
    xip.write_bytes(b"\0" * (APP - 0x02000000) + image)
    (OUTPUT / "fm1-bootmanager.bin").write_bytes(image)
    print(f"Built {xip} with {len(images)} standalone firmware entries")


if __name__ == "__main__":
    main()
