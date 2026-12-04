#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Open the macOS simulator on the complete signed library installed by the website."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import netboot
from sloop3_boot import build_hybrid_area


def packages(data, key):
    if len(data) < 56 or data[:4] != b"KRC2":
        raise ValueError("Invalid simulator catalog")
    count, = struct.unpack_from("<I", data, 4)
    prefix = data[:24]
    if (len(data) != 56 + 560*((count+5)//6) or
            not hmac.compare_digest(data[24:56], hmac.digest(key, prefix, "sha256"))):
        raise ValueError("Simulator catalog signature mismatch")
    found = []
    for page in range((count+5)//6):
        start = 56 + page*560
        block = data[start:start+528]
        tag = hmac.digest(key, prefix + struct.pack("<I",page) + block, "sha256")
        if not hmac.compare_digest(data[start+528:start+560], tag):
            raise ValueError("Simulator catalog page signature mismatch")
        for i in range(min(6,count-page*6)):
            title, obj, digest = netboot.CATALOG_ROW.unpack_from(block,i*88)
            if title.rstrip(b"\0").endswith(b" [NOR]"):
                found.append((netboot.object_name(obj.rstrip(b"\0").decode("ascii")), digest.hex()))
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("node-config","sloop-area","native","dock","kura","cache"):
        parser.add_argument("--"+name,type=Path,required=True)
    args = parser.parse_args()
    cfg = json.loads(args.node_config.read_text())
    endpoint = f"{cfg['host']}:{cfg['port']}"
    cache = args.cache.resolve()
    cache.mkdir(parents=True,exist_ok=True)
    env = {**os.environ, "KURA_OBJECT_KEY":cfg["object_key"]}
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        def read(name, dest):
            subprocess.run([args.kura/"target/release/kura-object",endpoint,"get",name,dest],env=env,check=True)
        work = Path(tmp)
        catalog = work/"catalog"
        read("fm1-sim",catalog)
        for name, digest in packages(catalog.read_bytes(),netboot.read_key(cfg["catalog_key"],"Catalog key")):
            dest = cache/(digest+".fwsc")
            if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
                continue
            path = work/(digest+".part")
            read(name,path)
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"{name}: release digest mismatch")
            path.replace(dest)
        image, mailbox, _ = build_hybrid_area(args.sloop_area.read_bytes(),args.node_config.resolve(),
                                              args.dock.resolve(),args.kura.resolve(),"fm1-sim",True)
        path = work/"preview.area"
        with path.open("xb") as file:
            file.write(image)
        subprocess.run([args.native.resolve(),path,mailbox,endpoint,"--sloop3"],check=True,
                       env={**os.environ,"FM1_PREVIEW_PACKAGES":str(cache)})


if __name__ == "__main__":
    main()
