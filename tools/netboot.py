#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Build FM-1 RAM firmware, a Kura catalog, and an XIP launcher."""

import argparse
from binascii import crc_hqx
from collections import Counter
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import struct
import subprocess

from build import APP, ENTRY_PREFIX, PLATFORM, ROOT, load_image, tool

OUT = ROOT / "build" / "netboot"
LAYOUT = (ROOT / "firmware/netboot_layout.h").read_text()
HEADER = struct.Struct("<4s5I32s2I")
CATALOG_PREFIX = struct.Struct("<4sI16s")
CATALOG_ROW = struct.Struct("<24s32s32s")
TEST_OBJECT_KEY = bytes(range(32))
TEST_CATALOG_KEY = bytes(range(32, 64))


def constant(name):
    return int(re.search(r"^#define " + name + r"\s+(0x[\dA-Fa-f]+|\d+)u", LAYOUT, re.M)[1], 0)


LOAD = constant("NB_LOAD_MIN")
END = constant("NB_RAM_END")
XIP_END = 0x0200A000
RADIO_XIP_END = 0x0200C000
BASE = constant("NB_SRAM_BASE")
BOARD = constant("NB_BOARD_FM1")
ABI = constant("NB_ABI_FELUCCA")
ICON_SIDE = constant("NB_ICON_SIDE")
ICON_COLORS = constant("NB_ICON_COLORS")
ICON_KEY_BYTES = constant("NB_ICON_KEY_BYTES")
CATALOG_TAG = constant("NB_CATALOG_TAG")
CATALOG_HEADER = constant("NB_CATALOG_HEADER")
CATALOG_PAGE_ROWS = constant("NB_CATALOG_PAGE_ROWS")
CATALOG_PAGE_BYTES = constant("NB_CATALOG_PAGE_BYTES")
CATALOG_OBJECT_MAX = 16 << 20  # Kura v0.2 KURA_OBJECT_MAX.
CATALOG_MAX = ((CATALOG_OBJECT_MAX - CATALOG_HEADER) // CATALOG_PAGE_BYTES) * CATALOG_PAGE_ROWS
assert HEADER.size == constant("NB_HEADER_BYTES")
assert CATALOG_PREFIX.size + CATALOG_TAG == CATALOG_HEADER
assert CATALOG_ROW.size == constant("NB_CATALOG_ROW")
assert CATALOG_PAGE_ROWS * CATALOG_ROW.size + CATALOG_TAG == CATALOG_PAGE_BYTES


def compile_image(name, source, address, script, headers=(), extra=(), flags=(), *, end=None):
    work = OUT / name
    work.mkdir(parents=True, exist_ok=True)
    linker = work / "app.ld"
    limit = end if end is not None else XIP_END if script == "netboot.ld" else END
    linker.write_text((PLATFORM / script).read_text().replace("@NB_LOAD_MIN@", f"{LOAD:#x}")
                      .replace("@NB_RAM_END@", f"{END:#x}")
                      .replace("@NB_XIP_START@", f"{address:#x}")
                      .replace("@NB_XIP_SIZE@", f"{limit - address:#x}"))
    paths = [PLATFORM / "crt0.S", *[PLATFORM / "hal" / (name + ".S")
             for name in ("fm1_vec", "fm1_isr", "fm1_cpu1")], source, *extra]
    include = [PLATFORM / d for d in ("src", "hal", "gen")]
    opts = ["-Oz", "-ffreestanding", "-fno-builtin", "-ffunction-sections", "-fdata-sections",
            "-Wno-unused-function", "-DFL_RANGE_OK(off,n)=0", *flags,
            *[f"-I{p}" for p in (*include, *headers)]]
    objects = []
    for index, path in enumerate(paths):
        obj = work / f"{index}-{path.stem}.o"
        tool("pi32v2/bin/clang", "-target", "pi32v2", *opts, "-c", path, "-o", obj)
        objects.append(obj)
    elf = work / "app.elf"
    tool("pi32v2/bin/ld", "--gc-sections", f"--Map={work / 'app.map'}",
         "-e", "_start", "-T", linker, *objects, "-o", elf)
    return load_image(elf, address, limit)


def pack(payload):
    if not (32 <= len(payload) <= END - LOAD and len(payload) % 4 == 0 and payload.startswith(ENTRY_PREFIX)):
        raise ValueError("RAM target exceeds its load window or lacks the FM-1 entry prefix")
    return HEADER.pack(b"KRB1", BOARD, LOAD, LOAD, len(payload), ABI,
                       hashlib.sha256(payload).digest(), 0, 0) + payload


LOCAL_RECORD = constant("NB_LOCAL_RECORD")
SLOT_LO = constant("NB_SLOT_LO")
SLOT_HI = constant("NB_SLOT_HI")
SECTOR = constant("NB_SECTOR")
SLOT_PARTS = constant("NB_SLOT_PARTS")
SLOT_RECORD = struct.Struct("<II32s")


def pack_shared(ram, regions):
    """Wrap a RAM entry and sector-aligned physical NOR extents in one signed-catalog object."""
    if ram[:4] != b"KRB1":
        raise ValueError("Expected standalone KRB1 entry")
    inspect(ram)
    _, board, load, entry, n, abi, ram_sha, _, _ = HEADER.unpack_from(ram)
    table = bytearray(ram_sha)
    extents = bytearray()
    for offset, data in regions:
        table.extend(SLOT_RECORD.pack(offset, len(data), hashlib.sha256(data).digest()))
        extents.extend(data)
    head = HEADER.pack(b"KRB2", board, load, entry, n, abi, hashlib.sha256(table).digest(), len(regions), 0)
    image = head + table + ram[HEADER.size:] + extents
    inspect(image)
    return image


def inspect(image):
    if len(image) < HEADER.size:
        raise ValueError("Truncated RAM image")
    tag, board, at, entry, n, abi, digest, r0, r1 = HEADER.unpack_from(image)
    if tag == b"KRB2":
        if not 1 <= r0 <= SLOT_PARTS or r1:
            raise ValueError("Invalid shared NOR header")
        start = HEADER.size + 32 + r0 * SLOT_RECORD.size
        table = image[HEADER.size:start]
        if len(image) < start + n or hashlib.sha256(table).digest() != digest:
            raise ValueError("Invalid shared NOR manifest")
        ram = HEADER.pack(b"KRB1", board, at, entry, n, abi, table[:32], 0, 0)
        inspect(ram + image[start:start + n])
        cursor, last = start + n, SLOT_LO
        for offset, size, sha in SLOT_RECORD.iter_unpack(table[32:]):
            if offset < last or not size or (size | offset) % SECTOR or offset + size > SLOT_HI:
                raise ValueError("Invalid shared NOR extent")
            if hashlib.sha256(image[cursor:cursor + size]).digest() != sha:
                raise ValueError("Shared NOR extent checksum mismatch")
            cursor += size
            last = offset + size
        if cursor != len(image):
            raise ValueError("Invalid shared NOR object length")
        return hashlib.sha256(image[:HEADER.size]).digest()
    if (tag != b"KRB1" or board != BOARD or abi != ABI or r0 or r1 or not LOAD <= at < END or
            at % 4 or at != entry or n < 32 or n % 4 or n > END - at or len(image) != HEADER.size + n):
        raise ValueError("Invalid RAM image header")
    if hashlib.sha256(image[HEADER.size:]).digest() != digest or not image[HEADER.size:].startswith(ENTRY_PREFIX):
        raise ValueError("RAM image does not match its SHA-256 or entry prefix")
    return hashlib.sha256(image[:HEADER.size]).digest()


def object_name(name):
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", name):
        raise ValueError(f"Invalid Kura object name: {name!r}")
    return name


def read_key(hex_key, label):
    if not re.fullmatch(r"[a-fA-F0-9]{64}", hex_key):
        raise ValueError(f"{label} needs 64 hexadecimal digits")
    return bytes.fromhex(hex_key)


def inspect_file(path):
    with path.open("rb") as file:
        return inspect(file.read(HEADER.size + END - LOAD + 1))


def pack_catalog(entries, key):
    if len(entries) > CATALOG_MAX or len(key) != 32:
        raise ValueError("Invalid catalog entry count or key length")
    rows = bytearray()
    names, objects = set(), set()
    for title, name, manifest in entries:
        encoded = title.encode("ascii")
        if not 1 <= len(encoded) <= 23 or not all(32 <= c < 127 for c in encoded) or not title.strip():
            raise ValueError(f"Firmware title must contain 1–23 printable ASCII characters: {title!r}")
        if title in names or name in objects:
            raise ValueError(f"Duplicate firmware title or Kura object: {title!r}, {name!r}")
        names.add(title)
        objects.add(name)
        rows += CATALOG_ROW.pack(encoded, object_name(name).encode("ascii"), manifest)
    prefix = CATALOG_PREFIX.pack(b"KRC2", len(entries), os.urandom(16))
    catalog = bytearray(prefix + hmac.digest(key, prefix, "sha256"))
    page_body = CATALOG_PAGE_BYTES - CATALOG_TAG
    for index, offset in enumerate(range(0, len(rows), page_body)):
        page = rows[offset:offset + page_body].ljust(page_body, b"\0")
        catalog += page + hmac.digest(key, prefix + struct.pack("<I", index) + page, "sha256")
    return catalog


def icon_key(manifest):
    return f"icon-{manifest[:ICON_KEY_BYTES].hex()}"


def pack_icon(image_path, manifest, key):
    from PIL import Image, ImageOps

    with Image.open(image_path) as source:
        source = ImageOps.exif_transpose(source).convert("RGBA")
        source.thumbnail((ICON_SIDE, ICON_SIDE), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (ICON_SIDE, ICON_SIDE), (9, 18, 24))
    canvas.paste(source, ((ICON_SIDE - source.width) // 2, (ICON_SIDE - source.height) // 2), source)
    indexed = canvas.quantize(colors=ICON_COLORS, dither=Image.Dither.NONE)
    palette = bytes(indexed.getpalette()).ljust(ICON_COLORS * 3, b"\0")
    colors = [(palette[i] >> 3) << 11 | (palette[i + 1] >> 2) << 5 | palette[i + 2] >> 3
              for i in range(0, ICON_COLORS * 3, 3)]
    pixels = bytes(indexed.tobytes())
    packed = bytes((a << 4) | b for a, b in zip(pixels[::2], pixels[1::2]))
    wire = b"ICN1" + manifest + struct.pack(f"<{ICON_COLORS}H", *colors) + packed
    return wire + hmac.digest(key, wire, "sha256")


def c_bytes(data):
    return "{" + ", ".join(f"0x{c:02x}" for c in data) + "}"


def build_community(name, dock):
    module = dock / "modules" / name
    headers = (dock / "firmware/dock", dock / "modules/lib", module, module / "engine")
    if name == "scintilla":
        extra = (module / "sc_module.c", module / "engine/sc_synth.c", module / "engine/sc_voice.c")
        flags = ("-O2", "-DHB_MODULE", "-DSC_LANES=2")
    else:
        extra = (module / "cs1_module.c",)
        flags = ("-O2",)
    return compile_image(name, ROOT / "examples/netboot_dock_synth.c", LOAD, "netboot_synth.ld",
                         headers, extra, flags)


def write_launcher_font(path):
    source = (PLATFORM / "gen" / "felucca_font.h").read_text()
    fields = re.search(r"FONT_S\s*=\s*\{\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),", source)
    if not fields or tuple(map(int, fields.groups())) != (16, 2, 32, 126):
        raise ValueError("Unexpected small font metrics")

    def numbers(name):
        match = re.search(r"FONT_S_" + name + r"\[\d+\]\s*=\s*\{([^}]+)\}", source)
        if not match:
            raise ValueError(f"Missing small font {name}")
        return [int(value.strip(), 0) for value in match[1].split(",") if value.strip()]

    data = bytes(numbers("DATA"))
    if (len(data) != 95 * 32 or numbers("ADV") != [8] * 95 or numbers("BW") != [12] * 95 or
            numbers("OFF") != list(range(0, len(data), 32))):
        raise ValueError("Unexpected small font glyph layout")
    rows = bytearray()
    for offset in range(0, len(data), 2):
        bits = int.from_bytes(data[offset:offset + 2], "big")
        # Retain the pen's eight columns. The original draws the first bit two pixels left of the pen.
        if bits & 0xC03F:
            raise ValueError("A small font glyph draws outside its eight-column cell")
        rows.append(bits >> 6)
    cells = [cell.strip(b"\0") for cell in (rows[i:i + 16] for i in range(0, len(rows), 16))]
    common = [row for row, _ in Counter(b"".join(cells)).most_common(15)]
    index = {row: i for i, row in enumerate(common)}
    # Index entries store the first visible row and the start in the nibble stream.
    # Codes 0..14 refer to frequent rows; 15 is followed by a literal byte.
    nibbles, offsets = [], []
    for glyph, cell in enumerate(cells):
        first = rows[glyph * 16:(glyph + 1) * 16].find(cell)
        offsets.append(len(nibbles) | (first << 12))
        for row in cell:
            if row in index:
                nibbles.append(index[row])
            else:
                nibbles.extend((15, row >> 4, row & 15))
    offsets.append(len(nibbles))
    if len(nibbles) >= 4096:
        raise ValueError("Compact small font offset overflow")
    if len(nibbles) % 2:
        nibbles.append(0)
    encoded = [hi << 4 | lo for hi, lo in zip(nibbles[::2], nibbles[1::2])]
    pixel_rows = ["    " + ", ".join(f"0x{byte:02x}" for byte in encoded[i:i + 16]) + ","
                  for i in range(0, len(encoded), 16)]
    glyph_offsets = ["    " + ", ".join(f"0x{offset:04x}" for offset in offsets[i:i + 8]) + ","
                     for i in range(0, len(offsets), 8)]
    path.write_text(
        "static const uint8_t FONT_S_ROWS[] = {" + ", ".join(map(str, common)) + "};\n"
        "static const uint8_t FONT_S_DATA[] = {\n" + "\n".join(pixel_rows) +
        "\n};\nstatic const uint16_t FONT_S_OFF[] = {\n" + "\n".join(glyph_offsets) +
        "\n};\nstatic const felucca_font_t FONT_S = "
        "{.h = 16, .first = 32, .last = 126, .off = FONT_S_OFF, .data = FONT_S_DATA};\n"
    )


def build_radio_source(dock_port, output_dir):
    """Apply the launcher scan policy to the pinned Dock port in the build directory."""
    source = output_dir / "kura-net.c"
    patch = ROOT / "patches/kura-scan.patch"
    subprocess.run(["patch", "-s", "-F", "0", "-o", str(source), str(dock_port / "net.c")],
                   input=patch.read_bytes(), check=True, cwd=output_dir)
    return source


def rf_calibration_copy(values):
    if "rf_calibration_copy" not in values:
        return None
    copy = bytes.fromhex(values["rf_calibration_copy"])
    if (len(copy) != 100 or copy[0] not in (0xAA, 0xAB, 0xAC, 0xAD) or
            crc_hqx(copy[:-2], 0) != int.from_bytes(copy[-2:], "little") or
            crc_hqx(copy[30:94], 0) != int.from_bytes(copy[94:96], "little")):
        raise ValueError("Invalid FM-1 RF calibration copy")
    return copy


def radio_config_from_backup(config, flash):
    if len(flash) != 0x100000:
        raise ValueError("Expected a full 1 MiB FM-1 NOR backup")
    # FM-1 VM candidates and calibration record sizes from Dock's ble_vm.h.
    sizes = {106: 2, 107: 7, 108: 20, 187: 68}
    candidates = ((0xE8000, 0x1000, 0xAC), (0xE7000, 0x1000, 0xAD),
                  (0x93000, 0x2000, 0xAA), (0x95000, 0x2000, 0xAB))
    for start, length, mark in candidates:
        vm = flash[start:start + length]
        if vm[:4] != b"\x55\xaa\xaa\x55":
            continue
        records, offset = {}, 4
        while offset + 4 <= length:
            check, low, middle, high = vm[offset:offset + 4]
            size = middle >> 4 | high << 4
            number = low | (middle & 15) << 8
            end = offset + 4 + size
            payload = vm[offset + 4:end]
            if end > length or crc_hqx(payload, 0) & 255 != check:
                break
            if number in sizes:
                if size == sizes[number]:
                    records[number] = payload
                else:
                    records.pop(number, None)
            offset = end
        if records.keys() != sizes.keys():
            continue
        record = records[187]
        if crc_hqx(record[:64], 0) != int.from_bytes(record[64:66], "little"):
            continue
        copy = bytes([mark]) + b"".join(records[key] for key in sizes)
        copy += crc_hqx(copy, 0).to_bytes(2, "little")
        return {**config, "rf_calibration_copy": copy.hex()}
    raise ValueError("No complete RF calibration in this FM-1 backup")


def build_launcher(image, catalog, config, dock, kura, local_emu=False, *, xip_region=None, shared=False):
    test = config is None
    radio = not test and not local_emu
    dk = dock / "modules/kura"
    if not (dk / "kura_auth.c").is_file() or (radio and not (dk / "net.c").is_file()):
        raise ValueError("--dock needs an FM1 Dock checkout with the Kura port")
    values = {} if test else json.loads(config.read_text())
    key = TEST_OBJECT_KEY if test else read_key(values["object_key"], "Kura object session key")
    fields = [f"static const uint8_t nb_object_key[32] = {c_bytes(key)};"]
    if catalog:
        catalog_key = TEST_CATALOG_KEY if test else read_key(values["catalog_key"], "Catalog key")
        if catalog_key == key:
            raise ValueError("Use a separate key for catalog authentication")
        fields += [f"static const char nb_catalog_object[] = {json.dumps(object_name(catalog))};",
                   f"static const uint8_t nb_catalog_key[32] = {c_bytes(catalog_key)};"]
    else:
        obj = object_name("fm1-netboot" if test else values["object"])
        fields += [f"static const char nb_object[] = {json.dumps(obj)};",
                   f"static const uint8_t nb_manifest_sha[32] = {c_bytes(inspect_file(image))};"]
    profile = "local" if local_emu else "usb" if test else "wifi"
    config_dir = OUT / profile
    config_dir.mkdir(parents=True, exist_ok=True)
    write_launcher_font(config_dir / "netboot_font.h")
    if radio:
        host, port = ipaddress.IPv4Address(values["host"]), values["port"]
        ssid, password = values["ssid"].encode(), values["password"].encode()
        if (not 0 < len(ssid) <= 32 or b"\0" in ssid or not 8 <= len(password) <= 64 or b"\0" in password or
                (len(password) == 64 and not re.fullmatch(b"[a-fA-F0-9]{64}", password)) or
                type(port) is not int or not 1 <= port <= 65535 or
                int(host) >> 24 in (0, 127) or int(host) >> 24 >= 224):
            raise ValueError("Invalid Wi-Fi or IPv4 configuration")
        copy = rf_calibration_copy(values)
        if copy is not None:
            fields += [f"static const uint8_t nb_rf_copy[100] = {c_bytes(copy)};",
                       "#define NB_RF_COPY nb_rf_copy"]
        fields += [f"#define NB_IP {int(host):#010x}u", f"#define NB_PORT {port}u",
                   f"static const char nb_ssid[] = {c_bytes(ssid + bytes(1))};",
                   f"static const char nb_password[] = {c_bytes(password + bytes(1))};"]
    hdr = config_dir / "netboot_config.h"
    # Generated configuration belongs only to this build. The normal manager never links it.
    with open(hdr, "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        f.write("\n".join(fields) + "\n")
    extra = [kura / "core/object_client.c", dk / "kura_auth.c"]
    if radio:
        (config_dir / "ble_rf_tables.h").write_bytes((PLATFORM / "hal/ble_rf_tables_v15.h").read_bytes())
        extra += [kura / "ports/fm1/object_io.c", build_radio_source(dk, config_dir), dock / "firmware/src/ble/ble_vm.c"]
    flags = []
    if local_emu:
        flags.append("-DNETBOOT_LOCAL_EMU")
        if catalog == "fm1-sim":
            flags.append("-DNETBOOT_SIM_LIBRARY")
    elif test:
        flags.append("-DNETBOOT_USB_TEST")
    if catalog:
        flags.append("-DNETBOOT_CATALOG")
    start, end, exec_min = xip_region or (APP, RADIO_XIP_END if radio else XIP_END, 0)
    if shared:
        if xip_region or not catalog:
            raise ValueError("Shared NOR requires a standalone catalog launcher")
        end = 0x02000000 + LOCAL_RECORD - 0x4000
        flags.append("-DNETBOOT_SHARED_NOR")
    if exec_min:
        flags.append(f"-DNETBOOT_XIP_EXEC_MIN={exec_min:#x}u")
    result = compile_image("loader-" + config_dir.name, ROOT / "firmware/netboot.c", start, "netboot.ld",
                           (config_dir, dk, dock / "firmware/hal", dock / "firmware/src/ble",
                            kura / "include", kura / "ports/fm1"), extra,
                           flags, end=end)
    path = config_dir / "fm1-netboot.xip"
    write_flags = os.O_RDWR | os.O_CREAT | os.O_TRUNC
    with os.fdopen(os.open(path, write_flags, 0o600), "wb") as f:
        f.write(bytes(start - 0x02000000) + result)
    print(f"{path}: {len(result)} loader bytes")
    return path


def launcher_area(xip):
    rel = APP - 0x02000000
    if not xip[rel:].startswith(ENTRY_PREFIX) or len(xip) > LOCAL_RECORD - 0x4000:
        raise ValueError("Resident launcher exceeds its partition or lacks entry")
    crc = crc_hqx(xip[rel:], 0)
    def record(address, size, attr, index, name):
        body = struct.pack("<HIIBBH16s", crc, address, size, attr, 0, index, name)
        return struct.pack("<H", crc_hqx(body, 0)) + body
    records = record(APP, len(xip), 0x83, 0, b"app_area_head")
    records += record(rel, len(xip) - rel, 0x82, 1, b"app.bin")
    return records.ljust(rel, b"\xff") + xip[rel:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    ops = parser.add_subparsers(dest="command", required=True)
    target = ops.add_parser("target", help="link FM-1 firmware for RAM")
    target.add_argument("--source", type=Path, default=ROOT / "examples/netboot_tone.c",
                        help="C application using the FM-1 platform")
    target.add_argument("--output", type=Path, default=OUT / "tone.krb")
    target.add_argument("--max-size", action="store_true", help="pad the test firmware to the entire load window")
    community = ops.add_parser("community", help="link a supported Dock community synth for SRAM")
    community.add_argument("name", choices=("scintilla", "cs1"))
    community.add_argument("--dock", required=True, type=Path)
    community.add_argument("--output", required=True, type=Path)
    catalog = ops.add_parser("catalog", help="authenticate a directory of RAM firmware")
    catalog.add_argument("output", type=Path)
    catalog.add_argument("--image", metavar=("TITLE", "OBJECT", "KRB"), nargs=3, action="append", default=[])
    icon = ops.add_parser("icon", help="authenticate artwork for one KRB1 firmware (requires Pillow)")
    icon.add_argument("image", type=Path, help="PNG, JPEG or WebP artwork")
    icon.add_argument("firmware", type=Path, help="KRB1 firmware this artwork belongs to")
    icon.add_argument("--output", type=Path, required=True)
    recovery = ops.add_parser("recover-radio", help="add RF calibration from this FM-1's backup to a private config")
    recovery.add_argument("config", type=Path)
    recovery.add_argument("backup", type=Path)
    recovery.add_argument("output", type=Path)
    launcher = ops.add_parser("launcher", help="build an FM-1 launcher")
    launcher.add_argument("image", type=Path, nargs="?", help="legacy single-image launcher")
    launcher.add_argument("--catalog", metavar="OBJECT", help="Kura object containing the firmware directory")
    launcher.add_argument("--dock", type=Path, required=True, help="FM1 Dock checkout with the Kura radio module")
    launcher.add_argument("--kura", type=Path, required=True)
    launcher.add_argument("--shared-nor", action="store_true", help="build the reusable NOR-slot launcher and JLFS .area")
    mode = launcher.add_mutually_exclusive_group(required=True)
    mode.add_argument("--config", type=Path, help="hardware Wi-Fi config JSON")
    mode.add_argument("--usb-test", action="store_true", help="simulator-only USB transport")
    args = parser.parse_args()
    try:
        if args.command == "target":
            payload = compile_image("target", args.source.resolve(), LOAD, "netboot_target.ld")
            if args.max_size:
                payload = payload.ljust(END - LOAD, b"\xff")
            args.output.write_bytes(pack(payload))
            print(f"{args.output}: {len(payload)} initialized bytes, window {END - LOAD} bytes")
        elif args.command == "community":
            payload = build_community(args.name, args.dock.resolve())
            args.output.write_bytes(pack(payload))
            print(f"{args.output}: {len(payload)} initialized RAM bytes")
        elif args.command == "catalog":
            key = read_key(os.environ.get("FM1_CATALOG_KEY", ""), "FM1_CATALOG_KEY")
            entries = [(title, name, inspect_file(Path(path))) for title, name, path in args.image]
            args.output.write_bytes(pack_catalog(entries, key))
            print(f"{args.output}: {len(entries)} firmware entries")
        elif args.command == "icon":
            key = read_key(os.environ.get("FM1_CATALOG_KEY", ""), "FM1_CATALOG_KEY")
            manifest = inspect_file(args.firmware)
            args.output.write_bytes(pack_icon(args.image, manifest, key))
            print(f"{args.output}: Kura object {icon_key(manifest)}")
        elif args.command == "recover-radio":
            config = radio_config_from_backup(
                json.loads(args.config.read_text()), args.backup.read_bytes()
            )
            with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as dest:
                json.dump(config, dest)
                dest.write("\n")
        else:
            if args.shared_nor and args.catalog is None and args.image is None:
                args.catalog = "fm1-shared"
            if (args.image is None) == (args.catalog is None):
                parser.error("provide a RAM image or --catalog OBJECT")
            launcher = build_launcher(args.image, args.catalog, args.config, args.dock.resolve(), args.kura.resolve(),
                                      shared=args.shared_nor)
            if args.shared_nor:
                area = launcher.with_suffix(".area")
                with os.fdopen(os.open(area, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "wb") as dest:
                    dest.write(launcher_area(launcher.read_bytes()))
    except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
