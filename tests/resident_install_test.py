#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Verify resident NOR switching and HOME + EDIT through the simulated SPL."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import netboot as nb
import netboot_native as native


def run(tmp, args):
    fixtures = tmp / "fixtures"
    subprocess.run(
        ["bun", ROOT / "tests/resident_fixtures.mjs", args.website, fixtures],
        check=True,
    )
    kura, dock = args.kura, args.dock
    soc = args.emu_source / "crates/fm1-soc"
    nb.OUT = native.OUT = tmp
    cfg = tmp / "netboot_config.h"
    cfg.write_text(f"""
static const uint8_t nb_object_key[32]={nb.c_bytes(nb.TEST_OBJECT_KEY)};
static const uint8_t nb_catalog_key[32]={nb.c_bytes(nb.TEST_CATALOG_KEY)};
static const uint8_t nb_backup_sha[32]={{1}};
#define nb_device_key 0x1980fu
static const char nb_catalog_object[]="fm1-native";
""")
    nb.write_launcher_font(tmp / "netboot_font.h")
    dk = dock / "modules/kura"
    stage = nb.compile_image(
        "loader-local",
        ROOT / "firmware/netboot.c",
        0x1C30000,
        "netboot.ld",
        (tmp, dk, kura / "include"),
        (kura / "core/object_client.c", dk / "kura_auth.c"),
        ["-DNETBOOT_LOCAL_EMU", "-DNETBOOT_CATALOG", "-DNETBOOT_NATIVE_INSTALLER"],
        end=0x1C7FD78,
    )
    app = tmp / "stage"
    app.write_bytes(stage)
    mailbox = native.mailbox_address()
    server = native.build_server(tmp, kura)
    driver = tmp / "driver"
    driver.mkdir()
    shutil.copy(ROOT / "tools/fm1_emu_hardware.rs", driver)
    (driver / "main.rs").write_bytes(
        (ROOT / "tools/native/netboot.rs").read_bytes()
        + (ROOT / "tests/native_installer_emu.rs").read_bytes()
    )
    (driver / "Cargo.toml").write_text(
        '[package]\nname="resident-test"\nversion="0.1.0"\nedition="2021"\n'
        + '[[bin]]\nname="test-app"\npath="main.rs"\n[dependencies]\n'
        + f"fm1-soc={{path={json.dumps(str(soc))}}}\n"
    )
    with (driver / "Cargo.toml").open("a") as manifest:
        manifest.write('\n[[bin]]\nname="check-gate"\npath="gate.rs"\n')
    shutil.copy(ROOT / "tests/resident_gate_emu.rs", driver / "gate.rs")
    subprocess.run(["cargo", "build", "--offline", "--release"], cwd=driver, check=True)
    stock = ["x0x", "jangada", "drumlab", "frasil", "local-area", "local-ram"]
    for name in stock:
        for mode in ("normal", "combo", "home", "edit"):
            subprocess.run(
                [
                    driver / "target/release/check-gate",
                    fixtures / f"{name}.fwsc",
                    fixtures / "stage",
                    mode,
                ],
                timeout=90,
                check=True,
            )
    pairs = [
        (stock[i], stock[(i + 1) % len(stock)], "install") for i in range(len(stock))
    ]
    pairs += [("x0x", "clipper", "reject"), ("x0x", "invalid-regions", "reject"), ("x0x", "jangada", "interrupt")]
    for index, (source, target, mode) in enumerate(pairs):
        print(f"{source} -> {target}, {mode}", flush=True)
        obj = fixtures / f"{target}.kni"
        catalog = tmp / f"catalog-{index}"
        catalog.write_bytes(
            nb.pack_catalog(
                [
                    (
                        "Firmware",
                        "fm1i-test",
                        hashlib.sha256(obj.read_bytes()[:64]).digest(),
                    )
                ],
                nb.TEST_CATALOG_KEY,
            )
        )
        card = tmp / f"card-{index}"
        card.mkdir()
        seed = fixtures / f"{source}.nor"
        expected = tmp / f"expected-{index}"
        data = bytearray(seed.read_bytes())
        if mode == "install":
            data[0x4000:0x93000] = (fixtures / f"{target}.nor").read_bytes()[
                0x4000:0x93000
            ]
        expected.write_bytes(data)
        with subprocess.Popen(
            [server, "--udp", "fm1i-test", obj, "fm1-resident", catalog],
            cwd=card,
            stdout=subprocess.PIPE,
            text=True,
        ) as node:
            try:
                port = node.stdout.readline().strip()
                assert port.isdecimal(), "Kura loopback server could not bind"
                subprocess.run(
                    [
                        driver / "target/release/test-app",
                        app,
                        fixtures / f"{source}.nor",
                        expected,
                        f"127.0.0.1:{port}",
                        mailbox,
                        mode,
                    ],
                    timeout=240,
                    check=True,
                )
            finally:
                node.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("website", "dock", "kura", "emu-source"):
        parser.add_argument(
            "--" + name, type=lambda path: Path(path).resolve(), required=True
        )
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args())
