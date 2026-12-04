#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Open the macOS FM-1 emulator with a Kura object node on loopback."""

import argparse
import ipaddress
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

from netboot import (LOAD, OUT, ROOT, TEST_CATALOG_KEY, build_launcher, compile_image, icon_key,
                     inspect_file, launcher_area, pack, pack_catalog, pack_icon, tool)

sys.path.insert(0, str(ROOT / "tests"))
from netboot_test import build_server


def build_frontend(emu_source):
    out = OUT / "native"
    out.mkdir(parents=True, exist_ok=True)
    sources = ROOT / "tools/native"
    manifest = out / "Cargo.toml"
    soc = json.dumps(str(emu_source / "crates/fm1-soc"))
    manifest.write_text(f"""[package]
name = "fm1-netboot-native"
version = "0.1.0"
edition = "2021"
[lib]
name = "fm1netboot"
path = "netboot.rs"
crate-type = ["cdylib"]
[dependencies]
fm1-soc = {{ path = {soc} }}
""")
    shutil.copyfile(sources / "netboot.rs", out / "netboot.rs")
    shutil.copyfile(sources.parent / "fm1_emu_hardware.rs", out / "fm1_emu_hardware.rs")
    subprocess.run(["cargo", "build", "--offline", "--release", "--manifest-path", manifest], check=True)
    bundle = out / "FM-1 Netboot.app"
    macos = bundle / "Contents/MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    library = macos / "libfm1netboot.dylib"
    shutil.copyfile(out / "target/release/libfm1netboot.dylib", library)
    subprocess.run(["install_name_tool", "-id", "@rpath/libfm1netboot.dylib", library], check=True)
    executable = macos / "fm1-netboot"
    subprocess.run(["clang", "-fobjc-arc", "-framework", "Cocoa", "-framework", "AVFoundation", sources / "main.m", library,
                    "-Wl,-rpath,@executable_path", "-o", executable], check=True)
    with (bundle / "Contents/Info.plist").open("wb") as file:
        plistlib.dump({"CFBundleExecutable": executable.name, "CFBundleName": "FM-1 Netboot",
                       "CFBundleIdentifier": "dev.fm1.netboot", "CFBundlePackageType": "APPL"}, file)
    subprocess.run(["codesign", "--force", "--sign", "-", library], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", bundle], check=True)
    return executable


def mailbox_address():
    symbols = tool("common/bin/objdump", "-t", OUT / "loader-local/app.elf", capture=True)
    for row in symbols.splitlines():
        fields = row.split()
        if len(fields) == 6 and fields[-1] == "nb_local_emu":
            return fields[0]
    raise ValueError("Launcher has no emulator network mailbox")


def catalog_objects(directory, payload, firmwares, artwork, catalog_object):
    objects = []
    rows = []
    artwork = {title: Path(path).resolve() for title, path in artwork}
    images = [
        (title, Path(path).resolve()) for title, path in firmwares
    ]
    if not images:
        for index in range(1, 15):
            image = pack(payload + index.to_bytes(4, "little"))
            path = directory / f"ram-tone-{index:02}.krb"
            path.write_bytes(image)
            images.append((f"RAM Tone {index:02}", path))
    icon_names = set()
    for index, (title, path) in enumerate(images, 1):
        name = f"native-ram-{index:02}"
        objects.extend([name, path])
        manifest = inspect_file(path)
        rows.append((title, name, manifest))
        if title in artwork:
            name = icon_key(manifest)
            if name in icon_names:
                raise ValueError("A firmware's artwork can only be supplied once")
            icon_names.add(name)
            icon = directory / f"{name}.icn"
            icon.write_bytes(pack_icon(artwork.pop(title), manifest, TEST_CATALOG_KEY))
            objects.extend([name, icon])
    if artwork:
        raise ValueError(f"No firmware matches artwork for {', '.join(artwork)}")
    catalog = directory / "catalog.krc"
    catalog.write_bytes(pack_catalog(rows, TEST_CATALOG_KEY))
    return [*objects, catalog_object, catalog]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emu-source", required=True, type=Path)
    parser.add_argument("--kura", type=Path)
    parser.add_argument("--dock", type=Path)
    parser.add_argument("--build-only", action="store_true", help="build the AppKit simulator without a launcher")
    parser.add_argument("--firmware", action="append", nargs=2, metavar=("TITLE", "KRB"), default=[])
    parser.add_argument("--artwork", action="append", nargs=2, metavar=("TITLE", "IMAGE"), default=[])
    parser.add_argument("--shared-nor", action="store_true", help="run the reusable launcher with encrypted 1 MiB NOR")
    parser.add_argument("--catalog", help="Kura catalog object name")
    parser.add_argument("--node-config", type=Path, help="connect to an existing Kura node using this JSON")
    parser.add_argument("--check", action="store_true", help="verify loopback paging and launch without opening a window")
    args = parser.parse_args()
    if args.catalog is None:
        args.catalog = "fm1-shared" if args.shared_nor else "fm1-catalog"
    if sys.platform != "darwin":
        parser.error("the native front end uses macOS AppKit")
    if args.node_config and (args.firmware or args.artwork or args.check):
        parser.error("--node-config reads an existing catalog on that node")
    emu = args.emu_source.resolve()
    if args.build_only:
        print(build_frontend(emu))
        return
    if not (args.kura and args.dock):
        parser.error("netboot needs --kura and --dock checkouts")
    kura, dock = args.kura.resolve(), args.dock.resolve()
    executable = build_frontend(emu)
    launcher = build_launcher(None, args.catalog, args.node_config, dock, kura, local_emu=True, shared=args.shared_nor)
    if args.shared_nor:
        area = launcher.with_suffix(".area")
        area.write_bytes(launcher_area(launcher.read_bytes()))
        launcher = area
    mailbox = mailbox_address()
    if args.node_config:
        config = json.loads(args.node_config.read_text())
        host, port = ipaddress.IPv4Address(config["host"]), config["port"]
        if host.is_unspecified or host.is_multicast or type(port) is not int or not 1 <= port <= 65535:
            parser.error("invalid Kura IPv4 address or port")
        subprocess.run([executable, launcher, mailbox, f"{host}:{port}"], check=True)
        return
    payload = None if args.firmware else compile_image("native-target", ROOT / "examples/netboot_tone.c",
                                                        LOAD, "netboot_target.ld")
    with tempfile.TemporaryDirectory(prefix="fm1-netboot-local-") as directory:
        home = Path(directory)
        server = build_server(home, kura)
        objects = catalog_objects(home, payload, args.firmware, args.artwork, args.catalog)
        with subprocess.Popen([server, "--udp", *objects], cwd=home, stdout=subprocess.PIPE, text=True) as node:
            try:
                port = node.stdout.readline().strip()
                if not port.isdecimal():
                    raise RuntimeError("Could not open the Kura object node on loopback")
                print(f"Local Kura node listening on 127.0.0.1:{port}", flush=True)
                command = [executable, launcher, mailbox, f"127.0.0.1:{port}"]
                if args.check:
                    command.append("--check-synth" if args.firmware else "--check")
                subprocess.run(command, check=True)
            finally:
                if node.poll() is None:
                    node.terminate()


if __name__ == "__main__":
    main()
