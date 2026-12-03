#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Prepare or stage one binary from a Kura catalog for the FM-1 emulator."""
import argparse
from contextlib import contextmanager
import ctypes as c
from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import tempfile
import time

from build import APP, DIRECTORY, ENTRY_PREFIX, IMAGE_END, IMAGE_MIN, MAX_IMAGES, ROOT, assemble

HEADER = struct.Struct("<4sIII")
ROW = struct.Struct("<24sIIIQ32s")
MAGIC = b"FBK1"
XIP_BASE = APP & 0xff000000


@dataclass(frozen=True)
class Image:
    name: str
    address: int
    size: int
    icon: int
    offset: int
    digest: bytes


def sha256(data):
    return hashlib.sha256(data).digest()


def fits(address, size):
    return IMAGE_MIN <= address < IMAGE_END and address % 4096 == 0 and 32 <= size <= IMAGE_END - address and size % 4 == 0


def check_image(payload, address):
    if not fits(address, len(payload)) or not payload.startswith(ENTRY_PREFIX):
        raise ValueError("image must be a standalone FM-1 binary linked for an aligned slot")


def make_catalog(inputs):
    if not 1 <= len(inputs) <= MAX_IMAGES:
        raise ValueError(f"expected 1–{MAX_IMAGES} firmware entries")
    table, body, names = bytearray(), bytearray(), set()
    for title, address, icon, payload in inputs:
        encoded = title.encode("ascii")
        if not 1 <= len(encoded) <= 23 or not all(32 <= b <= 126 for b in encoded) or encoded in names:
            raise ValueError(f"invalid or duplicate name: {title!r}")
        if not 0 <= icon <= 3:
            raise ValueError("icon must be 0–3")
        check_image(payload, address)
        names.add(encoded)
        at = HEADER.size + ROW.size * len(inputs) + len(body)
        table += ROW.pack(encoded, address, len(payload), icon, at, sha256(payload))
        body += payload
    catalog = HEADER.pack(MAGIC, len(inputs), ROW.size, 0) + table
    return catalog + body, sha256(catalog)


def fetch_catalog(peer, expected):
    header = peer.read(0, HEADER.size)
    magic, count, row_bytes, reserved = HEADER.unpack(header)
    if magic != MAGIC or not 1 <= count <= MAX_IMAGES or row_bytes != ROW.size or reserved:
        raise ValueError("invalid Kura boot catalog")
    if HEADER.size + count * ROW.size > peer.extent:
        raise ValueError("truncated Kura boot catalog")
    table = peer.read(HEADER.size, count * ROW.size)
    if not hmac.compare_digest(sha256(header + table), expected):
        raise ValueError("Kura catalog does not match the trusted SHA-256")
    images, names = [], set()
    end = HEADER.size + len(table)
    for label, address, size, icon, offset, digest in ROW.iter_unpack(table):
        name = label.rstrip(b"\0")
        if not 1 <= len(name) <= 23 or not all(32 <= b <= 126 for b in name) or name in names:
            raise ValueError("invalid or duplicate catalog name")
        if not fits(address, size) or icon > 3 or offset != end or size > peer.extent - end:
            raise ValueError("invalid firmware range in catalog")
        names.add(name)
        images.append(Image(name.decode("ascii"), address, size, icon, offset, digest))
        end += size
    if end != peer.extent:
        raise ValueError("unexpected bytes after the last firmware")
    return images


@contextmanager
def udp_library(kura):
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "kura_range.so"
        subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-O2", "-shared", "-fPIC",
                        "-D_POSIX_C_SOURCE=200809L", "-D_FILE_OFFSET_BITS=64",
                        "-I", kura / "include", "-I", kura / "ports/posix",
                        ROOT / "tools/kura_posix.c", kura / "ports/posix/udp.c",
                        kura / "core/resource.c", "-o", output], check=True)
        lib = c.CDLL(str(output))
        lib.fb_connect.argtypes = [c.c_int, c.c_uint32, c.c_uint, c.POINTER(c.c_void_p), c.POINTER(c.c_uint64)]
        lib.fb_read.argtypes = [c.c_void_p, c.c_uint64, c.c_void_p, c.c_size_t]
        lib.fb_retries.argtypes = [c.c_void_p]
        lib.fb_retries.restype = c.c_uint
        lib.fb_close.argtypes = [c.c_void_p]
        lib.fb_close.restype = None
        yield lib


class Peer:
    def __init__(self, lib, connection, window):
        self.lib = lib
        self.handle = c.c_void_p()
        extent = c.c_uint64()
        self.check(lib.fb_connect(connection.fileno(), secrets.randbits(32), window,
                                  c.byref(self.handle), c.byref(extent)), "connect")
        self.extent = extent.value

    @staticmethod
    def check(errno, operation):
        if errno:
            raise OSError(errno, f"Kura {operation}: {os.strerror(errno)}")

    def read(self, offset, bytes_to_read):
        data = c.create_string_buffer(bytes_to_read)
        self.check(self.lib.fb_read(self.handle, offset, data, bytes_to_read), f"read at {offset}")
        return data.raw

    def retries(self):
        return self.lib.fb_retries(self.handle)

    def close(self):
        self.lib.fb_close(self.handle)


@contextmanager
def publication(lib, endpoint, window):
    host, separator, port_text = endpoint.rpartition(":")
    if not separator or not host:
        raise ValueError("use HOST:PORT")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("invalid UDP port")
    addresses = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_DGRAM)
    family, kind, protocol, _, address = addresses[0]
    with socket.socket(family, kind, protocol) as sock:
        sock.connect(address)
        peer = Peer(lib, sock, window)
        try:
            yield peer
        finally:
            peer.close()


def verify_payload(image, payload):
    return len(payload) == image.size and hmac.compare_digest(sha256(payload), image.digest)


def fetch_image(peer, image, cache=None):
    cache_path = cache / (image.digest.hex() + ".bin") if cache is not None else None
    if cache_path is not None:
        try:
            with cache_path.open("rb") as file:
                cached = file.read(image.size + 1)
        except FileNotFoundError:
            pass
        else:
            start = time.perf_counter()
            if verify_payload(image, cached):
                check_image(cached, image.address)
                return cached, 0, time.perf_counter() - start, True
    start = time.perf_counter()
    data = peer.read(image.offset, image.size)
    transfer = time.perf_counter() - start
    start = time.perf_counter()
    if not verify_payload(image, data):
        raise ValueError("firmware does not match its trusted SHA-256")
    check_image(data, image.address)
    verify = time.perf_counter() - start
    if cache_path is not None:
        cache.mkdir(parents=True, exist_ok=True)
        write_atomic(cache_path, data, replace=True)
    return data, transfer, verify, False


def write_atomic(path, payload, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.close()
            if replace:
                pending.replace(path)
            else:
                os.link(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def xip_image(base, image, payload):
    start, directory = APP - XIP_BASE, DIRECTORY - XIP_BASE
    with base.open("rb") as file:
        prefix = file.read(directory + 4)
    if not prefix.startswith(b"\0" * start + ENTRY_PREFIX) or prefix[directory:] != b"FBL1":
        raise ValueError("base must be a fm1-bootmanager emulator image")
    return prefix[:start] + assemble(prefix[start:directory], [(image.name, image.address, image.icon, payload)])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("pack", help="build a Kura publication and print its catalog SHA-256")
    pack.add_argument("archive", type=Path)
    pack.add_argument("--image", action="append", nargs=4, required=True, metavar=("NAME", "XIP", "ICON", "BIN"))
    for name in ("list", "stage"):
        operation = commands.add_parser(name)
        operation.add_argument("endpoint")
        operation.add_argument("--kura", required=True, type=Path)
        operation.add_argument("--catalog-sha256", required=True)
        operation.add_argument("--window", type=int, choices=range(1, 7), default=6)
        if name == "stage":
            operation.add_argument("name")
            operation.add_argument("output", type=Path)
            operation.add_argument("--base", type=Path, default=ROOT / "build/fm1-bootmanager_xip.bin")
            operation.add_argument("--cache", type=Path)
    args = ap.parse_args()
    try:
        if args.command == "pack":
            catalog, digest = make_catalog([(name, int(xip, 0), int(icon), Path(path).read_bytes())
                                            for name, xip, icon, path in args.image])
            write_atomic(args.archive, catalog)
            print(digest.hex())
            return
        expected = bytes.fromhex(args.catalog_sha256)
        if len(expected) != 32:
            raise ValueError("provide a trusted 64-digit catalog SHA-256")
        with udp_library(args.kura.resolve()) as lib:
            start = time.perf_counter()
            with publication(lib, args.endpoint, args.window) as peer:
                images = fetch_catalog(peer, expected)
                catalog_ms = (time.perf_counter() - start) * 1000
                if args.command == "list":
                    for image in images:
                        print(f"{image.name}\t{image.size} B\tXIP {image.address:#010x}")
                    print(f"Catalog {catalog_ms:.1f} ms")
                    return
                image = next((e for e in images if e.name == args.name), None)
                if image is None:
                    raise ValueError(f"no firmware named {args.name!r}")
                data, transfer, verify, hit = fetch_image(peer, image, args.cache)
                stage_start = time.perf_counter()
                write_atomic(args.output, xip_image(args.base, image, data))
                stage_ms = (time.perf_counter() - stage_start) * 1000
                print(f"Catalog {catalog_ms:.1f} ms · Firmware {transfer*1000:.1f} ms · "
                      f"SHA-256 {verify*1000:.2f} ms · Emulator image {stage_ms:.1f} ms")
                print(f"Firmware bytes from Kura: {0 if hit else len(data)} · UDP retries: {peer.retries()}")
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        ap.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
