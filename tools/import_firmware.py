#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Generate Boot Manager launch assets from a supported original FM-1 image."""

import argparse
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request

import drumlab_ram
import firmware_profiles
import netboot
import sloop3_boot


PROFILES = netboot.ROOT / "profiles/firmware"
MAX_INPUT_BYTES = 16 * 1024 * 1024
DRUMLAB_TAG = "1.0.0-graduationday"
DRUMLAB_SOURCE_URL = f"https://codeload.github.com/pbarilla/drumlab/tar.gz/refs/tags/v{DRUMLAB_TAG}"
DRUMLAB_SOURCE_SHA256 = "66186705c08e330359059542ed72f6590ea9f6229c4aa86d273873b52fc3e844"
DRUMLAB_APP_SHA256 = "bbcf7db38cd0f131113b3e8e2892f79afda430e85d063e19e2f0ac815a9331e9"


def read_bounded(source):
    data = source.read(MAX_INPUT_BYTES + 1)
    if not data or len(data) > MAX_INPUT_BYTES:
        raise ValueError("The input must contain 1 byte to 16 MiB")
    return data


def identify(digest):
    if digest == sloop3_boot.AREA_SHA256:
        return "area", firmware_profiles.load_profile(PROFILES / "sloop3-3.4.4.json")
    if digest == DRUMLAB_APP_SHA256:
        return "app-bin", firmware_profiles.load_profile(PROFILES / "drumlab-ram.json")
    for path in sorted(PROFILES.glob("*.json")):
        profile = firmware_profiles.load_profile(path)
        boot = profile["boot"]
        if boot["method"] == "native-fwsc" and boot["sha256"] == digest:
            return "fwsc", profile
    raise ValueError(f"No adapter for this original image (SHA-256 {digest})")


def unpack_drumlab_source(archive, destination):
    if firmware_profiles.sha256(archive) != DRUMLAB_SOURCE_SHA256:
        raise ValueError("Drumlab source archive SHA-256 does not match the pinned release")
    root = f"drumlab-{DRUMLAB_TAG}"
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as source:
        for item in source:
            parts = PurePosixPath(item.name).parts
            if not parts or parts[0] != root or ".." in parts or not (item.isdir() or item.isfile()):
                raise ValueError("Unexpected path in the pinned Drumlab source archive")
            path = destination.joinpath(*parts)
            if item.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(item) as member, path.open("xb") as out:
                    shutil.copyfileobj(member, out)
    return destination / root


def build_drumlab(source_archive):
    if not os.environ.get("JIELI_TOOLCHAIN"):
        raise ValueError("Set JIELI_TOOLCHAIN to build the Drumlab RAM port, or use --target native with its FWSC")
    if source_archive:
        with source_archive.open("rb") as source:
            archive = read_bounded(source)
    else:
        with urllib.request.urlopen(DRUMLAB_SOURCE_URL, timeout=30) as source:
            archive = read_bounded(source)
    with tempfile.TemporaryDirectory() as temp:
        return drumlab_ram.build_ram_image(unpack_drumlab_source(archive, Path(temp)))


def publication_id(profile, image):
    return f"{profile['id'][:14]}-{firmware_profiles.sha256(image)[:12]}"


def generate(args):
    if args.output.exists():
        raise FileExistsError(args.output)
    with args.image.open("rb") as source:
        original = read_bounded(source)
    original_hash = firmware_profiles.sha256(original)
    original_format, profile = identify(original_hash)
    drumlab = profile["id"] in ("drumlab", "drumlab-ram")
    if args.target == "ram" and not drumlab:
        if profile["boot"]["method"] == "hybrid-xip":
            raise ValueError(f"{profile['title']} requires its matching NOR XIP area")
        raise ValueError(f"{profile['title']} has no standalone RAM port for this release")
    if args.target in ("native", "install") and original_format != "fwsc":
        raise ValueError(f"The {args.target} target requires a complete FWSC package")

    if args.sloop_launcher and (original_format != "area" or not all((args.node_config, args.dock, args.kura))):
        raise ValueError("The SLOOP launcher needs the original .area, --node-config, --dock and --kura")
    key_text = (json.loads(args.node_config.read_text())["catalog_key"] if args.node_config
                else os.environ.get("FM1_CATALOG_KEY"))
    key = netboot.read_key(key_text, "Catalog key") if key_text is not None else None
    if args.artwork and key is None:
        raise ValueError("Signing artwork needs --node-config or FM1_CATALOG_KEY")

    image = original
    if args.target == "shared" and original_format != "area":
        raise ValueError("No shared NOR port for this release")
    shared = args.target == "shared" or (args.target == "auto" and original_format == "area" and not args.sloop_launcher)
    if args.target == "hybrid" and original_format != "area":
        raise ValueError("No paired XIP port for this release")
    if shared:
        if args.sloop_launcher:
            raise ValueError("Use the independent shared NOR launcher")
        profile = firmware_profiles.load_profile(PROFILES / "sloop3-shared.json")
        image = sloop3_boot.pack_shared_image(original)
    elif original_format == "area":
        image = sloop3_boot.pack_ram_image(original)
    elif args.target in ("auto", "ram") and drumlab:
        profile = firmware_profiles.load_profile(PROFILES / "drumlab-ram.json")
        image = build_drumlab(args.drumlab_source)
    profile["original"] = {"format": original_format, "sha256": original_hash}

    # Keep the save identity stable and give every built image its own publication key.
    publication = publication_id(profile, image)
    asset = firmware_profiles.firmware_asset(profile, image, "fm1i-" + publication)
    name = "firmware.fwsc" if asset["format"] == "fwsc" else "firmware.krb"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as scratch:
        staged = Path(scratch) / "import"
        staged.mkdir(mode=0o700)
        image_file = staged / name
        image_file.write_bytes(image)
        (staged / "profile.json").write_text(json.dumps(profile, indent=2) + "\n")
        if asset["format"] in ("krb1", "krb2"):
            entry = {"title": profile["title"], "object": asset["key"], "image": name,
                     "manifest_sha256": asset["manifest_sha256"]}
            (staged / "catalog-entry.json").write_text(json.dumps(entry, indent=2) + "\n")
        if key is not None:
            firmware_profiles.bundle(profile, image_file, args.artwork, None, staged / "kura", key,
                                     publication=publication)
            if asset["format"] in ("krb1", "krb2"):
                catalog = "fm1-shared" if shared else "fm1-sloop3" if original_format == "area" else "fm1-import"
                row = (profile["title"], asset["key"], bytes.fromhex(asset["manifest_sha256"]))
                (staged / catalog).write_bytes(netboot.pack_catalog([row], key))
        if args.sloop_launcher:
            area, mailbox, _ = sloop3_boot.build_hybrid_area(original, args.node_config, args.dock.resolve(),
                                                           args.kura.resolve(), "fm1-sloop3", args.sloop_launcher == "local")
            (staged / "sloop3-hybrid.area").write_bytes(area)
            if mailbox:
                (staged / "mailbox").write_text(mailbox + "\n")
        if args.output.exists():
            raise FileExistsError(args.output)
        staged.rename(args.output)
    mode = "FWSC for installation" if args.target == "install" else profile["boot"]["method"]
    print(f"{profile['title']}: {mode}, {len(image):,} B → {args.output / name}")
    if key is not None:
        print(f"Publication {publication}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="original FWSC, pinned app.bin or SLOOP area")
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--target", choices=("auto", "ram", "shared", "hybrid", "native", "install"), default="auto",
                        help="ram requires a standalone SRAM port for this release")
    parser.add_argument("--drumlab-source", type=Path, help="use the pinned upstream source tarball offline")
    parser.add_argument("--node-config", type=Path, help="sign exported objects with this config's catalog key")
    parser.add_argument("--artwork", type=Path, help="optional artwork for the signed export")
    parser.add_argument("--sloop-launcher", choices=("local", "wifi"), help="also build SLOOP's paired XIP launcher")
    parser.add_argument("--dock", type=Path, help="fm1-dock checkout for the SLOOP launcher")
    parser.add_argument("--kura", type=Path, help="Kura checkout for the SLOOP launcher")
    try:
        generate(parser.parse_args())
    except (OSError, ValueError, TypeError, KeyError, ImportError, tarfile.TarError,
            urllib.error.URLError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
