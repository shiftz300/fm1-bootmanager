#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Package firmware profiles and archive SLOOP saved projects through Kura."""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

import netboot

NOR_BYTES = 1024 * 1024
PROJECT_START = 0x7A000
PROJECT_BANK_BYTES = 0xD000
PROJECT_REGION_BYTES = 2 * PROJECT_BANK_BYTES
SECTOR_BYTES = 4096
PAGE_BYTES = 256
GBP3 = struct.Struct("<4sIII4BI")
PROFILE_SCHEMA = "fm1-firmware-profile-v1"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def load_profile(path):
    profile = json.loads(path.read_text())
    if not isinstance(profile, dict):
        raise ValueError("Firmware profile must be a JSON object")
    netboot.object_name("fm1i-" + profile["id"])
    if not isinstance(profile["title"], str) or not profile["title"].strip():
        raise ValueError("Firmware title is missing")
    boot = profile["boot"]
    if boot["method"] not in ("ram", "hybrid-xip", "shared-nor", "native-fwsc"):
        raise ValueError("Unsupported boot method")
    if profile["persistence"] not in (None, "sloop3-gbp3"):
        raise ValueError("Unsupported persistence format")
    return profile


def firmware_asset(profile, image, firmware_key):
    digest = sha256(image)
    if profile["boot"]["method"] == "native-fwsc":
        if digest != profile["boot"]["sha256"]:
            raise ValueError("Expected the pinned FWSC release")
        image_format, identity = "fwsc", bytes.fromhex(digest)
    else:
        shared = profile["boot"]["method"] == "shared-nor"
        image_format, identity = ("krb2" if shared else "krb1"), netboot.inspect(image)
        if shared != (image[:4] == b"KRB2"):
            raise ValueError("Firmware container differs from its boot method")
        _, _, load, entry, *_ = netboot.HEADER.unpack_from(image)
        if load != int(profile["boot"]["load_address"], 0) or load != entry:
            raise ValueError("Firmware load address differs from its profile")
    return {"key": firmware_key, "format": image_format, "manifest_sha256": identity.hex(),
            "bytes": len(image), "sha256": digest}


def bundle(profile, image_path, artwork_path, firmware_key, output, catalog_key, *, publication=None):
    image = image_path.read_bytes()
    group = publication or profile["id"]
    grouped_key = "fm1i-" + group
    firmware_key = netboot.object_name(firmware_key or grouped_key)
    grouped = firmware_key == grouped_key
    if not grouped and (publication or profile["boot"]["method"] == "native-fwsc"):
        raise ValueError("Expected the firmware's grouped object key")
    asset = firmware_asset(profile, image, firmware_key)
    identity = bytes.fromhex(asset["manifest_sha256"])
    cover_key = "fm1c-" + group if grouped else netboot.icon_key(identity)
    profile_key = "fm1p-" + group if grouped else "cfg-" + identity.hex()[:28]
    if firmware_key in (cover_key, profile_key):
        raise ValueError("Firmware, artwork and profile need distinct object keys")
    cover = netboot.pack_icon(artwork_path, identity, catalog_key) if artwork_path else None
    data = {
        **profile,
        "schema": PROFILE_SCHEMA,
        "firmware": asset,
        "thumbnail": {"key": cover_key, "format": "icn1", "bytes": len(cover), "sha256": sha256(cover)} if cover else None,
    }
    if publication:
        data["publication"] = publication
    envelope = {"profile": data, "hmac_sha256": hmac.digest(catalog_key, canonical(data), "sha256").hex()}
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / output.name
        staged.mkdir()
        (staged / firmware_key).write_bytes(image)
        if cover:
            (staged / cover_key).write_bytes(cover)
        (staged / profile_key).write_text(json.dumps(envelope, indent=2) + "\n")
        staged.rename(output)
    print(f"Firmware {firmware_key}")
    if cover:
        print(f"Thumbnail {cover_key}")
    print(f"Profile {profile_key}")


def check_project(data):
    if not 16 <= len(data) <= PROJECT_BANK_BYTES - PAGE_BYTES or data[:4] != b"GBPJ" or not 1 <= data[4] <= 17:
        raise ValueError("Unsupported SLOOP 3 project")


def saved_project(snapshot):
    if len(snapshot) == NOR_BYTES:
        snapshot = snapshot[PROJECT_START:PROJECT_START + PROJECT_REGION_BYTES]
    if len(snapshot) != PROJECT_REGION_BYTES:
        raise ValueError("Expected a full 1 MiB NOR snapshot or the two SLOOP project banks")
    current = None
    for offset in range(0, len(snapshot), SECTOR_BYTES):
        bank_offset = offset % PROJECT_BANK_BYTES
        magic, sequence, size, crc, _, sector, _, _, header_crc = GBP3.unpack_from(snapshot, offset)
        if (magic != b"GBP3" or sector != bank_offset // SECTOR_BYTES or
                not 16 <= size <= PROJECT_BANK_BYTES - bank_offset - PAGE_BYTES or
                zlib.crc32(snapshot[offset:offset + GBP3.size - 4]) != header_crc):
            continue
        data = snapshot[offset + PAGE_BYTES:offset + PAGE_BYTES + size]
        if zlib.crc32(data) != crc or (current is not None and sequence <= current[0]):
            continue
        try:
            check_project(data)
        except ValueError:
            continue
        current = (sequence, data)
    if current is None:
        raise ValueError("No complete saved SLOOP project found")
    return current


def project_object(profile, name):
    if profile["persistence"] != "sloop3-gbp3":
        raise ValueError("This firmware profile has no project storage adapter")
    return netboot.object_name(f'{profile["id"]}-p-{name}')


def call_kura(args, action, key, path):
    config = json.loads(args.node_config.read_text())
    endpoint = f'{config["host"]}:{config["port"]}'
    env = {**os.environ, "KURA_OBJECT_KEY": config["object_key"]}
    subprocess.run([args.client, endpoint, action, key, path], env=env, check=True)


def signed_profile(path, name, catalog_key):
    envelope = json.loads(path.read_bytes())
    profile = envelope["profile"]
    expected = hmac.digest(catalog_key, canonical(profile), "sha256").hex()
    if not hmac.compare_digest(expected, envelope["hmac_sha256"]):
        raise ValueError("Firmware profile authentication failed")
    if profile["schema"] != PROFILE_SCHEMA or profile.get("publication", profile["id"]) != name:
        raise ValueError("Firmware profile does not match the requested ID")
    cover = profile["thumbnail"]
    if profile["firmware"]["key"] != "fm1i-" + name or (cover is not None and cover["key"] != "fm1c-" + name):
        raise ValueError("Firmware profile points outside its Kura folder")
    return profile


def check_asset(asset, path):
    if path.stat().st_size != asset["bytes"] or sha256(path.read_bytes()) != asset["sha256"]:
        raise ValueError(f"Firmware asset integrity check failed for {asset['key']}")


def grouped_command(args):
    name = args.id
    profile_key = netboot.object_name("fm1p-" + name)
    config = json.loads(args.node_config.read_text())
    key = netboot.read_key(config["catalog_key"], "Catalog key")
    if args.command == "publish":
        manifest = args.bundle / profile_key
        profile = signed_profile(manifest, name, key)
        assets = [profile[field] for field in ("firmware", "thumbnail") if profile[field] is not None]
        for asset in assets:
            check_asset(asset, args.bundle / asset["key"])
        for asset in assets:
            call_kura(args, "put", asset["key"], args.bundle / asset["key"])
        call_kura(args, "put", profile_key, manifest)
    else:
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / profile_key
            call_kura(args, "get", profile_key, manifest)
            profile = signed_profile(manifest, name, key)
            asset = profile["firmware"]
            if profile["boot"]["method"] != "native-fwsc" or asset["format"] != "fwsc":
                raise ValueError("This command requires a complete original FWSC profile")
            if profile["boot"]["sha256"] != asset["sha256"]:
                raise ValueError("The FWSC digest differs from the signed release digest")
            package = Path(temp) / f"{name}.fwsc"
            call_kura(args, "get", asset["key"], package)
            check_asset(asset, package)
            if args.command == "play":
                mode = "--check-fwsc" if args.check else "--fwsc"
                subprocess.run([args.native, mode, package], check=True)
            elif args.export:
                write_new(args.export, package.read_bytes())
                print(f"Verified FWSC exported to {args.export}")
            else:
                subprocess.run([args.flasher or "m-flasher", "firmware", package], check=True)


def write_new(path, data):
    with path.open("xb") as output:
        try:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        except OSError:
            path.unlink()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("bundle", help="write Kura objects for an image, thumbnail and signed profile")
    package.add_argument("profile", type=Path)
    package.add_argument("image", type=Path)
    package.add_argument("artwork", type=Path)
    package.add_argument("output", type=Path)
    package.add_argument("--object", help="override the grouped image key for an older catalog")
    publish = commands.add_parser("publish", help="publish the three assets to their Kura firmware folder")
    play = commands.add_parser("play", help="download, verify and start an original FWSC package in the native simulator")
    play.add_argument("--native", required=True, type=Path)
    play.add_argument("--check", action="store_true")
    install = commands.add_parser("install", help="verify an original FWSC from Kura and pass it to M-Flasher")
    destination = install.add_mutually_exclusive_group()
    destination.add_argument("--flasher", help="M-Flasher executable (default: m-flasher on PATH)")
    destination.add_argument("--export", type=Path, help="save the verified original package locally")
    for action in (publish, play, install):
        action.add_argument("id")
        action.add_argument("--node-config", required=True, type=Path)
        action.add_argument("--client", default="kura-object")
    publish.add_argument("bundle", type=Path)
    for command, help_text in (("save", "upload the newest verified project in a NOR snapshot"),
                               ("export", "download a verified project as a native .s3p file")):
        action = commands.add_parser(command, help=help_text)
        action.add_argument("profile", type=Path)
        action.add_argument("file", type=Path)
        action.add_argument("--name", required=True)
        action.add_argument("--node-config", required=True, type=Path)
        action.add_argument("--client", default="kura-object")
    args = parser.parse_args()
    try:
        if args.command in ("publish", "play", "install"):
            grouped_command(args)
            return
        profile = load_profile(args.profile)
        if args.command == "bundle":
            key = netboot.read_key(os.environ.get("FM1_CATALOG_KEY", ""), "FM1_CATALOG_KEY")
            bundle(profile, args.image, args.artwork, args.object, args.output, key)
            return
        key = project_object(profile, args.name)
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "project.s3p"
            if args.command == "save":
                sequence, data = saved_project(args.file.read_bytes())
                project.write_bytes(data)
                call_kura(args, "put", key, project)
                print(f"Saved {key}, NOR sequence {sequence}, SHA-256 {sha256(data)}")
            else:
                call_kura(args, "get", key, project)
                data = project.read_bytes()
                check_project(data)
                write_new(args.file, data)
                print(f"Exported {args.file}, {len(data)} B, SHA-256 {sha256(data)}")
    except (OSError, ValueError, TypeError, KeyError, ImportError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
