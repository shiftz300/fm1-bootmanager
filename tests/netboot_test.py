#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Use the production Kura object server and replay its UDP payloads over virtual USB."""

import argparse
from array import array
import hmac
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from netboot import (BASE, END, HEADER, LOAD, OUT, CATALOG_HEADER, CATALOG_PAGE_BYTES, CATALOG_PAGE_ROWS,
                     CATALOG_ROW, TEST_OBJECT_KEY, TEST_CATALOG_KEY, inspect, pack, pack_catalog, tool)

KEY = "fm1-netboot"
CATALOG_KEY = "fm1-catalog"
FIRST = 0x464D314E45544200
WIRE = struct.Struct(">4sBBBBQQQQIHH")
NOR_SIZE = 0x100000


def query(name, seq, offset=0, n=0):
    key = name.encode("ascii")
    packet = WIRE.pack(b"KOW1", 2 if n else 1, 0, len(key), 0, FIRST + seq, 0,
                       1 if n else 0, offset, n, 0, 0) + key
    return packet + hmac.digest(TEST_OBJECT_KEY, packet, "sha256")[:16]


def queries(name, size, after=0, header=HEADER.size, body=True):
    reads = [(0, header)] if header else []
    if body:
        reads += [(at, min(1024, size - at)) for at in range(header, size, 1024)]
    for seq, (offset, n) in enumerate([(0, 0), *reads], after + 1):
        yield query(name, seq, offset, n)


def build_server(home, kura):
    exe = home / "kura-object-node"
    node = kura / "firmware/cyd-node"
    command = [os.environ.get("CXX", "c++"), "-std=c++17", "-O2", "-I", kura / "include",
               "-I", kura / "tests/object-shim", "-I", node, ROOT / "tests/netboot_kura.cpp",
               node / "object_store.cpp", node / "object_wire.cpp", "-o", exe]
    if sys.platform != "darwin":
        command.append("-lcrypto")
    subprocess.run(command, check=True)
    return exe


def build_emu_driver(home, source, elf):
    driver = home / "emu"
    driver.mkdir()
    (driver / "main.rs").write_bytes((ROOT / "tests/netboot_emu.rs").read_bytes())
    (driver / "fm1_emu_hardware.rs").write_bytes((ROOT / "tools/fm1_emu_hardware.rs").read_bytes())
    soc = json.dumps(str(source / "crates/fm1-soc"))
    manifest = driver / "Cargo.toml"
    manifest.write_text(f"""[package]
name = "netboot-emu-driver"
version = "0.1.0"
edition = "2021"
[[bin]]
name = "netboot-emu-driver"
path = "main.rs"
[dependencies]
fm1-soc = {{ path = {soc} }}
""")
    subprocess.run(["cargo", "build", "--offline", "--release", "--manifest-path", manifest], check=True)
    symbols = tool("common/bin/objdump", "-t", elf, capture=True)
    addresses = {}
    for row in symbols.splitlines():
        fields = row.split()
        if len(fields) == 6 and fields[-1] in ("packet_serial", "fragments", "nb_test_sends"):
            addresses[fields[-1]] = fields[0]
    if not {"packet_serial", "fragments"} <= addresses.keys():
        raise ValueError("The test launcher ELF must contain packet_serial and fragments")
    return (driver / "target/release/netboot-emu-driver", addresses["packet_serial"],
            addresses["fragments"], addresses.get("nb_test_sends", "0"))


def replay(server, directory, objects, queries, actions=None):
    command = [server]
    for name, image in objects.items():
        file = directory / f"{name}.object"
        file.write_bytes(image)
        command.extend([name, file])
    requests = b"".join(struct.pack("<H", len(p)) + p for p in queries)
    replies = subprocess.run(command, input=requests, cwd=directory, check=True, stdout=subprocess.PIPE).stdout
    events = []
    at, when = 0, 1400
    for index in range(len(queries)):
        if actions:
            events.extend(actions.get(index, ()))
        n, = struct.unpack_from("<H", replies, at)
        packet = replies[at + 2:at + 2 + n]
        assert len(packet) == n
        serial = index + 1
        fragments = []
        for offset in range(0, n, 32):
            data = packet[offset:offset + 32]
            body = bytearray((0xf0, 0x7d, serial & 127, serial >> 7, offset // 32, n & 127, n >> 7))
            for i in range(0, len(data), 7):
                group = data[i:i + 7]
                body.append(sum((b >> 7) << j for j, b in enumerate(group)))
                body.extend(b & 127 for b in group)
            body.append(0xf7)
            fragments.append(body.hex())
        # Replay in both orders so an interruption can fall in different fragments.
        for cycle in (fragments, reversed(fragments), fragments):
            for fragment in cycle:
                events.append(f"{when}:{fragment}")
                when += 2
            when += 7
        when += 28 if index == 0 else 20
        if index == 1:
            when += 180  # Give the status redraw time to complete before the body.
        at += 2 + n
    if actions:
        events.extend(actions.get(len(queries), ()))
    assert at == len(replies), "Unexpected Kura reply count"
    schedule = directory / "packets.txt"
    schedule.write_text(";".join(events))
    return schedule, when


def make_flash(launcher, directory):
    flash = bytearray(b"\xff" * NOR_SIZE)
    flash[0x4000:0x4000 + len(launcher)] = launcher
    for at in (0x3100, 0x79000, 0xff000):
        flash[at:at + 8] = b"KEEP RAM"
    nor = directory / "nor.bin"
    nor.write_bytes(flash)
    return nor, flash


def paced_run(driver, nor, schedule, image_path, directory, mode):
    runner, serial, fragments, sends = driver
    subprocess.run([runner, nor, schedule, image_path, serial, fragments, mode, directory.name, sends],
                   cwd=directory, check=True, timeout=300)


def exercise(server, live, driver, launcher, image, directory, accept):
    directory.mkdir()
    (directory / "work").mkdir()
    schedule, done = replay(server, directory, {KEY: image}, list(queries(KEY, len(image))))
    nor, flash = make_flash(launcher, directory)
    assert image[HEADER.size:HEADER.size + 128] not in flash
    if driver:
        paced_run(driver, nor, schedule, directory / f"{KEY}.object", directory, "single")
        return
    empty = directory / "empty.xip"
    empty.touch()
    ram = directory / "ram.bin"
    env = dict(os.environ, FM1_STRICT="1", FM1_USB_SEND="@" + str(schedule),
               FM1_DUMPRAM=str(ram), FM1_BENCH_KEYS="1000:3,1090:3^")
    with (directory / "emu.log").open("wb") as log, open(os.devnull, "wb") as discard:
        subprocess.run([live, "--bin", empty, "--flash", nor, "--usb", "--shot", str(done + 2400),
                        "--lcd-only", "--record", "-"], cwd=directory, env=env, check=True,
                       stderr=log, stdout=discard, timeout=300)
    assert nor.read_bytes() == flash, "the RAM launch modified NOR"
    regs = ram.read_bytes()
    reached = struct.unpack_from("<I", regs, 0xB0FC)[0] == 0x4B524231
    data = (directory / "work/audio.raw").read_bytes()
    audio = array("h")
    audio.frombytes(data)
    peak = max(map(abs, audio), default=0)
    assert reached == accept and (peak > 100) == accept, (reached, peak, directory)
    start = LOAD - BASE
    n = len(image) - HEADER.size
    assert start + n <= END - BASE
    assert regs[start:start + n] == image[HEADER.size:], "Kura did not deliver all payload bytes"
    print(f"{directory.name}: {len(image) - HEADER.size} RAM payload bytes, audio {peak}, NOR unchanged")


def exercise_catalog(server, driver, launcher, image, home, negatives):
    if driver[-1] == "0":
        raise ValueError("Catalog tests require a catalog USB launcher ELF")
    selected = 67
    payload = image[HEADER.size:]
    if len(payload) == END - LOAD:
        payload = payload[:-4]
    alternate = pack(payload + b"MENU")
    default_digest, selected_digest = inspect(image), inspect(alternate)
    target_key = "ram-tone-choose-the-final-object"
    assert len(target_key) == 32
    entries = [(f"RAM Tone {i + 1:02}", target_key if i == selected else f"ram-tone-{i:02}",
                selected_digest if i == selected else default_digest) for i in range(71)]
    catalog = pack_catalog(entries, TEST_CATALOG_KEY)

    def run(case, directory_bytes, selected_image=None, body=True, page_error=False,
            legacy=False, rejected_legacy_image=None):
        directory = home / case
        directory.mkdir()
        objects = {CATALOG_KEY: directory_bytes}
        requests = [query(CATALOG_KEY, 1), query(CATALOG_KEY, 2, 0, min(len(directory_bytes), CATALOG_HEADER))]
        actions = {}

        def append_actions(*items):
            actions.setdefault(len(requests), []).extend(items)

        def read_page(index):
            offset = CATALOG_HEADER + index * CATALOG_PAGE_BYTES
            requests.append(query(CATALOG_KEY, len(requests) + 1, offset, CATALOG_PAGE_BYTES))

        def read_legacy():
            for at in range(0, len(directory_bytes), 1024):
                requests.append(query(CATALOG_KEY, len(requests) + 1, at, min(1024, len(directory_bytes) - at)))

        if legacy:
            read_legacy()
            if rejected_legacy_image is not None:
                key = entries[0][1]
                objects[key] = rejected_legacy_image
                append_actions("select:0")
                requests += list(queries(key, len(rejected_legacy_image), after=len(requests)))
                # A rejected body has overwritten the legacy cache in the staging area.
                append_actions("turn:8")
                read_legacy()
            else:
                append_actions("turn:8")
            append_actions(f"expect:{len(requests)}")
        elif selected_image is not None or page_error:
            read_page(0)
            append_actions("turn:3", f"expect:{len(requests)}", f"turn:{CATALOG_PAGE_ROWS - 3}", f"expect:{len(requests) + 1}")
            read_page(1)
            if not page_error:
                append_actions("turn:-1", f"expect:{len(requests) + 1}")
                read_page(0)
                append_actions("turn:1", f"expect:{len(requests) + 1}")
                read_page(1)
                for page in range(2, selected // CATALOG_PAGE_ROWS + 1):
                    append_actions(f"turn:{CATALOG_PAGE_ROWS}", f"expect:{len(requests) + 1}")
                    read_page(page)
                append_actions(f"turn:{selected % CATALOG_PAGE_ROWS}", f"expect:{len(requests)}")
        if selected_image is not None:
            append_actions("select:0")
            objects[target_key] = selected_image
            requests += list(queries(target_key, len(selected_image), after=len(requests), body=body))
        schedule, _ = replay(server, directory, objects, requests, actions)
        nor, flash = make_flash(launcher, directory)
        assert alternate[HEADER.size:HEADER.size + 128] not in flash
        expected = directory / "expected.krb"
        expected.write_bytes(selected_image if body and selected_image is not None else b"")
        paced_run(driver, nor, schedule, expected, directory, "catalog")

    run("verified", catalog, alternate)
    if negatives:
        bad_catalog = bytearray(catalog)
        bad_catalog[CATALOG_HEADER - 1] ^= 0x80
        run("bad-catalog", bad_catalog)
        bad_page = bytearray(catalog)
        bad_page[CATALOG_HEADER + CATALOG_PAGE_BYTES * 2 - 1] ^= 0x80
        run("bad-page", bad_page, page_error=True)
        run("empty-catalog", pack_catalog([], TEST_CATALOG_KEY))
        run("replaced-image", catalog, image, body=False)
        bad_image = bytearray(alternate)
        bad_image[-1] ^= 0x80
        run("altered", catalog, bad_image)
        legacy = bytearray(struct.pack("<4sHH", b"KRC1", 9, 0))
        for title, obj, digest in (*entries[:8], entries[selected]):
            legacy += CATALOG_ROW.pack(title.encode("ascii"), obj.encode("ascii"), digest)
        legacy += hmac.digest(TEST_CATALOG_KEY, legacy, "sha256")
        run("verified-legacy", legacy, alternate, legacy=True)
        bad_legacy_image = bytearray(image)
        bad_legacy_image[-1] ^= 0x80
        run("verified-legacy-after-rejection", legacy, alternate, legacy=True,
            rejected_legacy_image=bad_legacy_image)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kura", required=True, type=Path)
    emulator = p.add_mutually_exclusive_group(required=True)
    emulator.add_argument("--live", type=Path, help="fm1-live for the short USB replay")
    emulator.add_argument("--emu-source", type=Path, help="fm1-emu 0.5.1 checkout for paced replay")
    p.add_argument("--elf", type=Path, default=OUT / "loader-usb/app.elf",
                   help="the ELF matching --launcher (paced replay only)")
    p.add_argument("--catalog-test", action="store_true", help="test a launcher for the fm1-catalog object")
    p.add_argument("--image", type=Path, default=OUT / "tone.krb")
    p.add_argument("--launcher", type=Path, default=OUT / "usb/fm1-netboot.xip")
    p.add_argument("--skip-negative", action="store_true", help="run only the intact image")
    p.add_argument("--artifacts", type=Path, help="preserve the test RAM, NOR and logs in a new directory")
    args = p.parse_args()
    if args.catalog_test and not args.emu_source:
        p.error("--catalog-test requires --emu-source")
    image = args.image.read_bytes()
    launcher = args.launcher.read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        if args.artifacts:
            cases = args.artifacts.resolve()
            cases.mkdir()
        else:
            cases = home
        server = build_server(home, args.kura.resolve())
        live = args.live.resolve() if args.live else None
        driver = build_emu_driver(home, args.emu_source.resolve(), args.elf.resolve()) if args.emu_source else None
        if args.catalog_test:
            exercise_catalog(server, driver, launcher, image, cases, not args.skip_negative)
            return
        exercise(server, live, driver, launcher, image, cases / "verified", True)
        if not args.skip_negative:
            bad = bytearray(image)
            bad[-1] ^= 0x80
            exercise(server, live, driver, launcher, bad, cases / "altered", False)


if __name__ == "__main__":
    main()
