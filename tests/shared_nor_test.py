#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Run cold boot, cache reuse, guest switching and sector repair on a persistent 1 MiB NOR."""
import argparse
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
import sloop3_boot as sloop


def diagnostic(home):
    source, obj, elf, binary = (home / ("probe." + ext) for ext in ("S", "o", "elf", "bin"))
    source.write_text(".text\n.globl _start\n_start:\nr0 = 0x01c0f100\nr1 = 0x4e4f5232\n[r0] = r1\n1: goto 1b\n")
    nb.tool("pi32v2/bin/clang", "-target", "pi32v2", "-c", source, "-o", obj)
    nb.tool("pi32v2/bin/ld", "-e", "_start", "-Ttext=0x02010000", obj, "-o", elf)
    nb.tool("common/bin/objcopy", "-j", ".text", "-O", "binary", elf, binary)
    ram = nb.pack(sloop.entry_stub(nb.LOAD, 0x02010000).ljust(32, b"\0"))
    return nb.pack_shared(ram, [(nb.SLOT_LO, binary.read_bytes().ljust(nb.SECTOR, b"\xff"))])


def run(home, args):
    nb.OUT = native.OUT = home
    launcher = nb.build_launcher(None, "fm1-shared", None, args.dock, args.kura, True, shared=True)
    area = home / "launcher.area"
    area.write_bytes(nb.launcher_area(launcher.read_bytes()))
    mailbox = native.mailbox_address()
    server = native.build_server(home, args.kura)
    driver = home / "driver"
    driver.mkdir()
    (driver / "main.rs").write_bytes((ROOT / "tools/native/netboot.rs").read_bytes() +
                                     (ROOT / "tests/shared_nor_emu.rs").read_bytes())
    shutil.copy(ROOT / "tools/fm1_emu_hardware.rs", driver)
    soc = json.dumps(str(args.emu_source.resolve() / "crates/fm1-soc"))
    (driver / "Cargo.toml").write_text(f'[package]\nname="slot-test"\nversion="0.1.0"\nedition="2021"\n'
                                      f'[[bin]]\nname="slot-test"\npath="main.rs"\n[dependencies]\nfm1-soc={{path={soc}}}\n')
    subprocess.run(["cargo", "build", "--offline", "--release"], cwd=driver, check=True)
    drumlab = [args.drumlab_stock.resolve()] if args.drumlab_stock else []
    def boot(image, mode, previous=None, corrupt=False):
        catalog = home / "catalog"
        catalog.write_bytes(nb.pack_catalog([("Firmware", "fm1i-test", nb.inspect(image))], nb.TEST_CATALOG_KEY))
        file = home / "image"
        if corrupt:
            # Damage the first extent after the table and the RAM payload.
            image = bytearray(image)
            head = nb.HEADER.unpack_from(image)
            image[nb.HEADER.size + 32 + head[-2] * nb.SLOT_RECORD.size + head[4]] ^= 1
        file.write_bytes(image)
        output = home / (mode + ".nor")
        card = home / ("card-" + mode)
        card.mkdir()
        with subprocess.Popen([server, "--udp", "fm1i-test", file, "fm1-shared", catalog],
                              cwd=card, stdout=subprocess.PIPE, text=True) as node:
            try:
                endpoint = "127.0.0.1:" + node.stdout.readline().strip()
                subprocess.run([driver / "target/release/slot-test", area, mailbox, endpoint,
                                previous or "-", output, mode,*drumlab], check=True, timeout=300)
            finally:
                node.terminate()
        return output
    image = sloop.pack_shared_image(args.sloop_area.read_bytes())
    probe = diagnostic(home)
    # No Kura node is listening during these cold boots.
    def offline(previous, mode):
        output = home / (mode + ".nor")
        subprocess.run([driver / "target/release/slot-test", area, mailbox, "127.0.0.1:9",
                        previous, output, mode,*drumlab], check=True, timeout=180)
        assert output.read_bytes() == previous.read_bytes()
    if args.drumlab_stock:
        if not args.ram_image:
            raise ValueError("--drumlab-stock requires its --ram-image")
        installed = boot(args.ram_image.read_bytes(), "ram")
        offline(installed,"offline")
        subprocess.run([driver/"target/release/slot-test",area,mailbox,"127.0.0.1:9",
                        "-",home/"unused","drumlab-stock",*drumlab],check=True,timeout=180)
        return
    cold = boot(image, "cold")
    assert boot(image, "network-auto", cold).read_bytes() == cold.read_bytes()
    warm = boot(image, "warm", cold)
    assert warm.read_bytes() == cold.read_bytes()
    switched = boot(probe, "probe", warm)
    def changed(a, b):
        left, right = a.read_bytes(), b.read_bytes()
        assert len(left) == len(right) == 1 << 20
        return [i for i in range(0, len(left), nb.SECTOR) if left[i:i+nb.SECTOR] != right[i:i+nb.SECTOR]]
    assert changed(warm, switched) == [nb.LOCAL_RECORD, nb.SLOT_LO, nb.SLOT_LO + nb.SECTOR]
    offline(switched, "offline-probe")
    rejected = boot(image, "reject", switched, corrupt=True)
    assert rejected.read_bytes() == switched.read_bytes()
    repaired = boot(image, "repair", switched)
    assert repaired.read_bytes() == cold.read_bytes()
    ram_image = args.ram_image.read_bytes() if args.ram_image else nb.pack(
        nb.compile_image("tone", ROOT / "examples/netboot_tone.c", nb.LOAD, "netboot_target.ld"))
    installed = boot(ram_image, "ram", repaired)
    offline(installed, "offline")
    offline(installed, "offline-home")
    offline(installed, "offline-edit")
    damaged = home / "damaged.nor"
    data = bytearray(installed.read_bytes())
    data[nb.SLOT_LO + 1024] ^= 1
    damaged.write_bytes(data)
    offline(damaged, "offline-damaged")
    print("Shared slot survives reboot, switches XIP guests, rejects corruption and repairs one changed sector.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dock", "kura", "emu-source", "sloop-area"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--drumlab-stock",type=Path,help="compare this original FWSC and the RAM port with discrete pad hits")
    parser.add_argument("--ram-image", type=Path, help="standalone audio firmware for an unplugged cold boot")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), parser.parse_args())
