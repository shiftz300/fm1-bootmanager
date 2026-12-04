#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Reboot after a sealed Kura install and recover its pre-write NOR backup."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import compact_sloop
import compact_stage
import netboot as nb
import netboot_native as native
import pack_sealed

CLI = ROOT / "tools/native-install/sealed_cli.mjs"
FIXTURE = ROOT / "tests/sealed_flash_fixture.mjs"


def build_driver(work, args):
    nb.OUT = native.OUT = work
    (work / "netboot_config.h").write_text(f"""
static const uint8_t nb_object_key[32]={nb.c_bytes(nb.TEST_OBJECT_KEY)};
static const uint8_t nb_catalog_key[32]={nb.c_bytes(nb.TEST_CATALOG_KEY)};
static const uint8_t nb_backup_sha[32]={{0}};
#define nb_device_key 0x980fu
""")
    nb.write_launcher_font(work / "netboot_font.h")
    dk = args.dock / "modules/kura"
    loader = nb.compile_image(
        "loader-local",
        ROOT / "firmware/netboot.c",
        0x01C30000,
        "netboot.ld",
        (work, dk, args.kura / "include"),
        (
            args.kura / "core/object_client.c",
            dk / "kura_auth.c",
            dk / "wifi/wifi_crypto.c",
        ),
        [
            "-DNETBOOT_LOCAL_EMU",
            "-DNETBOOT_CATALOG",
            "-DNETBOOT_NATIVE_INSTALLER",
            "-DNETBOOT_SEALED_INSTALLER",
            "-DWIFI_SWCCMP=1",
        ],
        end=0x01C40000,
    )
    app = work / "installer.bin"
    app.write_bytes(loader)
    driver = work / "driver"
    driver.mkdir()
    shutil.copy(ROOT / "tools/fm1_emu_hardware.rs", driver)
    shutil.copy(ROOT / "tests/sealed_reboot_emu.rs", driver / "reboot.rs")
    (driver / "main.rs").write_bytes(
        (ROOT / "tools/native/netboot.rs").read_bytes()
        + (ROOT / "tests/native_installer_emu.rs").read_bytes()
    )
    soc = json.dumps(str(args.emu_source / "crates/fm1-soc"))
    core = json.dumps(str(args.emu_source / "crates/fm1-core"))
    (driver / "Cargo.toml").write_text(
        '[package]\nname="sealed-test"\nversion="0.1.0"\nedition="2021"\n'
        '[[bin]]\nname="install"\npath="main.rs"\n'
        '[[bin]]\nname="reboot"\npath="reboot.rs"\n'
        f"[dependencies]\nfm1-soc={{path={soc}}}\nfm1-core={{path={core}}}\n"
    )
    subprocess.run(["cargo", "build", "--offline", "--release"], cwd=driver, check=True)
    return (
        app,
        driver / "target/release",
        native.mailbox_address(),
        native.build_server(work, args.kura),
    )


def fixtures(work, args, config):
    files = args.website / "public/fm1"
    with_config = json.loads(config.read_text())
    pair = compact_stage.pairing(with_config)
    stage, _ = compact_stage.build_fetch(
        work / "radio", args.dock, args.kura, args.installer.read_bytes()
    )
    radio = work / "radio.bin"
    radio.write_bytes(stage)
    packed = compact_sloop.compress(stage, work, args.upkr)
    entries = json.loads((args.website / "src/fm1-catalog.json").read_text())
    firmware = {item["profile"]["id"]: files / item["file"] for item in entries}
    rows = []
    for name in (
        "mvave-v15", "mvave-v16", "sloop", "clipper",
        "x0x", "jangada", "frasil", "drumlab",
    ):
        slot = work / name
        slot.mkdir()
        source = files / "sloop3-3.4.4.area" if name == "sloop" else firmware[name]
        contents = pack_sealed.companion(
            source, slot, stage, packed, pair, args.upkr, 0x980F
        )
        area, sealed = slot / "private.area", slot / "image"
        area.write_bytes(contents)
        subprocess.run(["bun", CLI, "seal", config, area, sealed], check=True)
        if source.suffix == ".fwsc":
            stock_area = (slot / "original.area").read_bytes()
            (original_entry,) = struct.unpack_from("<I", stock_area, 4)
        else:
            original_entry = compact_sloop.sloop.SLOOP_RAM
        rows.append((name, area, sealed, original_entry))
    return radio, rows


def read_backup(work, args, node, objects, config, seed):
    names = [
        item.name[2:-2] for item in objects.glob("k_fm1b-*.a") if len(item.name) == 33
    ]
    assert len(names) == 1
    prefix = names[0]
    directory = work / "backup"
    directory.mkdir()
    environment = {**os.environ, "KURA_OBJECT_KEY": nb.TEST_OBJECT_KEY.hex()}
    for suffix in ("", *("-" + format(i, "x") for i in range(16))):
        name = prefix + suffix
        subprocess.run(
            [args.client, node, "get", name, directory / name],
            env=environment,
            stdout=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
    restored = work / "restored.bin"
    manifest = directory / prefix
    subprocess.run(["bun", CLI, "restore", config, manifest, restored], check=True)
    assert restored.read_bytes() == seed.read_bytes()
    first_part = directory / (prefix + "-0")
    corrupt = bytearray(first_part.read_bytes())
    corrupt[0] ^= 1
    first_part.write_bytes(corrupt)
    rejected = subprocess.run(
        ["bun", CLI, "restore", config, manifest, work / "wrong.bin"],
        capture_output=True,
    )
    assert rejected.returncode and not (work / "wrong.bin").exists()
    print("restored the 1 MiB backup; rejected a modified component", flush=True)


def run(work, args):
    config = work / "pairing.json"
    config.write_text(
        json.dumps(
            dict(
                host="192.0.2.1",
                port=9042,
                ssid="test",
                password="test-passphrase",
                object_key=nb.TEST_OBJECT_KEY.hex(),
                catalog_key=nb.TEST_CATALOG_KEY.hex(),
                device_key=0x980F,
            )
        )
    )
    app, driver, mailbox, server = build_driver(work, args)
    radio, rows = fixtures(work, args, config)
    seed = work / "seed.nor"
    entries = json.loads((args.website / "src/fm1-catalog.json").read_text())
    stock = next(item["file"] for item in entries if item["profile"]["id"] == "mvave-v15")
    subprocess.run(
        ["bun", FIXTURE, "seed", args.website / "public/fm1" / stock, seed],
        check=True,
    )
    cases = [(*row, True) for row in rows]
    name, area, sealed, original_entry = rows[0]
    damaged = work / "corrupt-image"
    damaged.write_bytes(sealed.read_bytes()[:-1] + bytes([sealed.read_bytes()[-1] ^ 1]))
    cases.append((name, area, damaged, original_entry, False))

    for index, (name, area, sealed, original_entry, success) in enumerate(cases):
        card = work / f"card-{index}"
        card.mkdir()
        expected, installed = card / "expected.nor", card / "installed.nor"
        if success:
            subprocess.run(
                ["bun", FIXTURE, "install", area, expected, seed], check=True
            )
        else:
            shutil.copyfile(seed, expected)
        catalog = card / "catalog"
        digest = hashlib.sha256(sealed.read_bytes()[:80]).digest()
        catalog.write_bytes(
            nb.pack_catalog([(name, "fm1i-test", digest)], nb.TEST_CATALOG_KEY)
        )
        with subprocess.Popen(
            [server, "--udp", "fm1i-test", sealed, "fm1-sealed", catalog],
            cwd=card,
            stdout=subprocess.PIPE,
            text=True,
        ) as node:
            try:
                port = node.stdout.readline().strip()
                assert port.isdecimal()
                host = f"127.0.0.1:{port}"
                objects = card / "KURA/objects"
                subprocess.run(
                    [
                        driver / "install",
                        app,
                        seed,
                        expected,
                        host,
                        mailbox,
                        "install" if success else "reject",
                        objects,
                        installed,
                    ],
                    timeout=600,
                    check=True,
                )
                if not success:
                    assert not list(objects.glob("k_fm1b-*"))
                    continue
                read_backup(card, args, host, objects, config, seed)
            finally:
                node.terminate()
        firmware = card / "cold.fwsc"
        entry = subprocess.check_output(
            ["bun", FIXTURE, "wrap", installed, firmware],
            text=True,
        ).strip()
        pair = 0x02000000 + area.read_bytes().index(b"FM1-NATIVE-V1" + bytes(3))
        print(name, flush=True)
        subprocess.run(
            [
                driver / "reboot", firmware, radio, entry, f"{pair:x}",
                f"{original_entry:x}", name,
            ],
            timeout=150,
            check=True,
        )
        seed = installed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("website", "dock", "kura", "emu-source", "installer", "client"):
        parser.add_argument(
            "--" + name, type=lambda value: Path(value).resolve(), required=True
        )
    parser.add_argument("--upkr", default="upkr")
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args())
