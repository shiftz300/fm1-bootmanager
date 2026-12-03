#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Run the real Kura file worker and stage a downloaded FM-1 emulator image."""
import argparse
from contextlib import contextmanager
import heapq
import json
from pathlib import Path
import selectors
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

from emulator_test import run

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from build import APP, DIRECTORY, assemble
from kura_boot import SECTOR, XIP_BASE, fetch_catalog, fetch_image, make_catalog, publication, udp_library, xip_image

WIRE = struct.Struct(">4sIQQII")


class Relay:
    def __init__(self, selector, client_side, server_side, upstream, delay):
        self.selector = selector
        self.client_side = client_side
        self.server_side = server_side
        self.upstream = upstream
        self.delay = delay
        self.requests = []
        self.pending = []
        self.stop = threading.Event()
        self.client = None

    def traffic(self):
        while not self.stop.is_set():
            now = time.monotonic()
            while self.pending and self.pending[0][0] <= now:
                _, data, destination = heapq.heappop(self.pending)
                self.client_side.sendto(data, destination)
            timeout = min(0.02, max(0, self.pending[0][0] - now)) if self.pending else 0.02
            for key, _ in self.selector.select(timeout):
                data, address = key.fileobj.recvfrom(2048)
                if key.fileobj is self.client_side:
                    self.client = address
                    if len(data) == WIRE.size:
                        self.requests.append(WIRE.unpack(data))
                    self.server_side.sendto(data, self.upstream)
                elif self.client is not None:
                    heapq.heappush(self.pending, (time.monotonic() + self.delay, data, self.client))


@contextmanager
def serve(worker, file, delay=0):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server, \
         socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client_side, \
         socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server_side, \
         selectors.DefaultSelector() as selector:
        for sock in (server, client_side, server_side):
            sock.bind(("127.0.0.1", 0))
        selector.register(client_side, selectors.EVENT_READ)
        selector.register(server_side, selectors.EVENT_READ)
        relay = Relay(selector, client_side, server_side, server.getsockname(), delay)
        proc = subprocess.Popen([worker, "file", file], stdin=server, stdout=subprocess.DEVNULL)
        thread = threading.Thread(target=relay.traffic)
        thread.start()
        try:
            yield f"127.0.0.1:{client_side.getsockname()[1]}", relay
        finally:
            relay.stop.set()
            thread.join()
            proc.terminate()
            proc.wait(timeout=5)


def exercise(kura, worker, live, temp):
    wave = (ROOT / "build/wave-test.bin").read_bytes().ljust(256 * 1024, b"\xff")
    grid = (ROOT / "build/grid-test.bin").read_bytes()
    # Both images are linked for different addresses. The network store need
    # not reserve space for address gaps that exist in a local XIP image.
    encoded, digest = make_catalog([
        ("Wave Test", 0x02020000, 0, wave), ("Grid Test", 0x02040000, 1, grid),
    ])
    archive = temp / "boot.fbk"
    archive.write_bytes(encoded)
    with udp_library(kura) as lib:
        with serve(worker, archive, delay=0.01) as (endpoint, relay):
            timings = {}
            for depth in (1, 6):
                before = len(relay.requests)
                start = time.perf_counter()
                with publication(lib, endpoint, depth) as peer:
                    entries = fetch_catalog(peer, digest)
                    catalog_ms = (time.perf_counter() - start) * 1000
                    wave_entry, grid_entry = entries
                    result, transfer, verification, hit = fetch_image(
                        peer, wave_entry, temp / "cache" if depth == 6 else None)
                    assert result == wave and not hit
                    assert peer.retries() == 0
                requests = relay.requests[before:]
                assert len(requests) == 3 + 256  # HELLO + two catalog reads + only selected image
                assert all(offset + size <= grid_entry.offset for _, op, _, offset, _, size in requests if op == 3)
                timings[depth] = transfer
                print(f"Window {depth}: catalog {catalog_ms:.1f} ms, 256 KiB {transfer*1000:.1f} ms, "
                      f"SHA-256 {verification*1000:.2f} ms")
            assert timings[6] < timings[1] / 2

            before = len(relay.requests)
            with publication(lib, endpoint, 6) as peer:
                wave_entry = fetch_catalog(peer, digest)[0]
                result, transfer, _, hit = fetch_image(peer, wave_entry, temp / "cache")
                assert result == wave and transfer == 0 and hit
            assert len(relay.requests) - before == 3
            print("Verified cache hit: zero firmware bytes fetched")

            with publication(lib, endpoint, 6) as peer:
                try:
                    fetch_catalog(peer, bytes(32))
                except ValueError as exc:
                    assert "trusted SHA-256" in str(exc)
                else:
                    raise AssertionError("untrusted catalog was accepted")

        corrupt = bytearray(encoded)
        corrupt[wave_entry.offset + 100] ^= 1
        archive.write_bytes(corrupt)
        with serve(worker, archive) as (endpoint, _), publication(lib, endpoint, 6) as peer:
            wave_entry = fetch_catalog(peer, digest)[0]
            try:
                fetch_image(peer, wave_entry)
            except ValueError as exc:
                assert "trusted SHA-256" in str(exc)
            else:
                raise AssertionError("corrupt firmware was accepted")

    # Exercise the public commands as well as the transport API.
    archive.write_bytes(encoded)
    staged = temp / "cli-stage.bin"
    with serve(worker, archive) as (endpoint, _):
        cli = [sys.executable, ROOT / "tools/kura_boot.py"]
        options = ["--kura", kura, "--catalog-sha256", digest.hex()]
        listed = subprocess.check_output([*cli, "list", endpoint, *options], text=True)
        assert "Wave Test" in listed and "Grid Test" in listed
        target = [*cli, "stage", endpoint, "Wave Test", staged, *options, "--cache", temp / "cache"]
        staged_output = subprocess.check_output(target, text=True)
        assert "Firmware bytes from Kura: 0" in staged_output
        original = staged.read_bytes()
        assert subprocess.run(target, capture_output=True).returncode != 0
        assert staged.read_bytes() == original

    if live is not None:
        assert staged.read_bytes() == xip_image(ROOT / "build/fm1-bootmanager_xip.bin", wave_entry, result)
        assert run(live, staged, temp, "1000:3,1080:3^") == (0x464D3101, 0xB0070000)
        print("Downloaded firmware launched in fm1-live")


    compact = (ROOT / "build/fm1-bootmanager_xip.bin").read_bytes()
    prefix = APP - XIP_BASE
    manager = compact[prefix:DIRECTORY - XIP_BASE]
    legacy = temp / "legacy-base.bin"
    legacy.write_bytes(compact[:prefix] + assemble(manager, [], version2=False))
    assert xip_image(legacy, wave_entry, wave)[DIRECTORY - XIP_BASE:][:4] == b"FBL1"
    try:
        xip_image(legacy, wave_entry, wave, autoboot=True)
    except ValueError as exc:
        assert "Rebuild the boot manager" in str(exc)
    else:
        raise AssertionError("automatic boot was staged with a legacy base")

    # Two adjacent changed sectors and a new partial tail. Every saved byte
    # still has to match the new catalog's per-sector SHA-256.
    updated = bytearray(wave + b"tail" * 9)
    updated[SECTOR + 13] ^= 0x80
    updated[2 * SECTOR + 17] ^= 0x01
    delta, delta_digest = make_catalog([("Wave Test", wave_entry.address, 0, updated),
                                        ("Grid Test", 0x02040000, 1, grid)], incremental=True)
    archive.write_bytes(delta)
    newest = temp / "delta-stage.bin"
    with serve(worker, archive) as (endpoint, relay):
        cmd = [sys.executable, ROOT / "tools/kura_boot.py", "stage", endpoint, "Wave Test", newest,
               "--kura", kura, "--catalog-sha256", delta_digest.hex(), "--reuse", staged,
               "--json", "--autoboot"]
        profile = json.loads(subprocess.check_output(cmd, text=True))
        assert profile["download_bytes"] == 2 * SECTOR + 36
        assert profile["reused_bytes"] == len(updated) - profile["download_bytes"]
        assert all(profile[key] >= 0 for key in
                   ("connect_ms", "catalog_ms", "download_ms", "verify_ms", "stage_ms"))
        with udp_library(kura) as lib, publication(lib, endpoint, 6) as peer:
            new_entry = fetch_catalog(peer, delta_digest)[0]
        expected = xip_image(ROOT / "build/fm1-bootmanager_xip.bin", new_entry, updated, autoboot=True)
        assert newest.read_bytes() == expected
        payload_requests = {(off, n) for _, op, _, off, _, n in relay.requests
                            if op == 3 and off >= new_entry.offset}
        assert all((new_entry.offset + SECTOR <= off and off + n <= new_entry.offset + 3 * SECTOR)
                   or (off == new_entry.offset + len(wave) and n == 36) for off, n in payload_requests)
        assert sum(n for _, n in payload_requests) == 2 * SECTOR + 36
        print(f"Incremental stage fetched {profile['download_bytes']} B and reused {profile['reused_bytes']} B")
    if live is not None:
        assert run(live, newest, temp, "") == (0x464D3101, 0xB0070000)

    broken = bytearray(delta)
    broken[new_entry.offset + SECTOR + 13] ^= 0x80
    archive.write_bytes(broken)
    unavailable = temp / "corrupt-delta.bin"
    with serve(worker, archive) as (endpoint, _):
        cmd[3], cmd[5] = endpoint, unavailable
        rejected = subprocess.run(cmd, capture_output=True, text=True)
        assert rejected.returncode and "trusted SHA-256" in rejected.stderr and not unavailable.exists()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kura", type=Path)
    ap.add_argument("--worker", type=Path)
    ap.add_argument("--live", type=Path)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        exercise(args.kura.resolve(), (args.worker or args.kura / "build/kura-udp-worker").resolve(),
                 args.live.resolve() if args.live else None, Path(directory))
