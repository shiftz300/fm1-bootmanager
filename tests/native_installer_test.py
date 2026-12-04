#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Exercise the RAM installer, protected ranges and rejection paths on the modeled board."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
import netboot as nb
import netboot_native as native

def run(tmp, args):
    nb.OUT = native.OUT = tmp
    size = 1 << 20
    seed = bytes(range(256)) * (size // 256)
    seedfile = tmp/"seed"
    seedfile.write_bytes(seed)
    # Same compiled C installer; model only the exchange of Wi-Fi datagrams.
    config = tmp/"netboot_config.h"
    config.write_text(f"""
static const uint8_t nb_object_key[32] = {nb.c_bytes(nb.TEST_OBJECT_KEY)};
static const uint8_t nb_catalog_key[32] = {nb.c_bytes(nb.TEST_CATALOG_KEY)};
static const uint8_t nb_backup_sha[32] = {nb.c_bytes(hashlib.sha256(seed).digest())};
#define nb_device_key 0x980fu
static const char nb_catalog_object[] = "fm1-native";
""")
    dk=args.dock/"modules/kura"
    nb.write_launcher_font(tmp/"netboot_font.h")
    stage = nb.compile_image("loader-local", ROOT/"firmware/netboot.c",0x1c30000,"netboot.ld",
        (tmp,dk,args.kura/"include"),(args.kura/"core/object_client.c",dk/"kura_auth.c"),
        ["-DNETBOOT_LOCAL_EMU","-DNETBOOT_CATALOG","-DNETBOOT_NATIVE_INSTALLER"],end=0x1c7fd78)
    app = tmp/"installer.bin"
    app.write_bytes(stage)
    mailbox = native.mailbox_address()
    server = native.build_server(tmp,args.kura)
    driver = tmp/"driver"
    driver.mkdir()
    (driver/"main.rs").write_bytes((ROOT/"tools/native/netboot.rs").read_bytes()+
                                    (ROOT/"tests/native_installer_emu.rs").read_bytes())
    shutil.copy(ROOT/"tools/fm1_emu_hardware.rs",driver)
    soc=json.dumps(str(args.emu_source/"crates/fm1-soc"))
    (driver/"Cargo.toml").write_text(f'[package]\nname="native-test"\nversion="0.1.0"\nedition="2021"\n'
        f'[[bin]]\nname="native-test"\npath="main.rs"\n[dependencies]\nfm1-soc={{path={soc}}}\n')
    subprocess.run(["cargo","build","--offline","--release"],cwd=driver,check=True)
    if args.website:
        entries=json.loads((args.website/"src/fm1-catalog.json").read_text())
        images=[(args.website/"public/fm1/sloop3-3.4.4.area","area")]
        for entry in entries:
            method=entry["profile"]["boot"]["method"]
            if method in ("native-fwsc","ram"):
                images.append((args.website/"public/fm1"/entry["file"],"fwsc" if method=="native-fwsc" else "ram"))
    else:
        images=[(args.firmware,args.format)]
    for index,(firmware,format_) in enumerate(images):
        obj = tmp/"object"
        subprocess.run(["bun","--eval", """
    import {nativeObject} from "./tools/native-install/installer.js";
    const bytes = await Bun.file(process.argv[1]).bytes();
    await Bun.write(process.argv[2],await nativeObject(bytes,process.argv[3]));
    """,firmware,obj,format_],cwd=ROOT,check=True)
        original=obj.read_bytes()
        catalog=tmp/"catalog"
        catalog.write_bytes(nb.pack_catalog([("Install","fm1i-test",hashlib.sha256(original[:64]).digest())],nb.TEST_CATALOG_KEY))
        n=int.from_bytes(original[12:16],"little")
        data=original[64+n//4096*32:]
        target=tmp/"expected"
        target.write_bytes(seed[:0x4000]+data+seed[0x4000+n:])
        modes = ("install","reject-corrupt","reject-backup","interrupt") if index == 0 else ("install",)
        for mode in modes:
            card=tmp/f"{index}-{mode}"
            card.mkdir()
            obj.write_bytes(original[:-1]+bytes([original[-1]^1]) if mode=="reject-corrupt" else original)
            seedfile.write_bytes(bytes([seed[0]^1])+seed[1:] if mode=="reject-backup" else seed)
            with subprocess.Popen([server,"--udp","fm1i-test",obj,"fm1-native",catalog],cwd=card,
                                  stdout=subprocess.PIPE,text=True) as node:
                try:
                    print(f"{firmware.name} {mode}",flush=True)
                    host="127.0.0.1:"+node.stdout.readline().strip()
                    subprocess.run([driver/"target/release/native-test",app,seedfile,target,host,mailbox,
                                    "reject" if mode.startswith("reject") else mode],check=True,timeout=320)
                finally:
                    node.terminate()

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("kura","dock","emu-source"):
        parser.add_argument("--"+name,type=lambda p:Path(p).resolve(),required=True)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--website",type=lambda p:Path(p).resolve())
    source.add_argument("--firmware",type=lambda p:Path(p).resolve())
    parser.add_argument("--format",choices=("area","fwsc","ram"))
    args=parser.parse_args()
    if args.firmware and not args.format:
        parser.error("--firmware needs --format")
    with tempfile.TemporaryDirectory() as path:
        run(Path(path),args)
