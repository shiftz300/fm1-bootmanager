# SPDX-License-Identifier: GPL-3.0-only
"""Build the read-only Wi-Fi stage bound to an exact published APP1 object."""

from binascii import crc_hqx
from hashlib import sha256
from ipaddress import IPv4Address
import struct

import netboot as nb


def pairing(config):
    def field(text, limit):
        data = text.encode("utf-8")
        if b"\0" in data or len(data) > limit:
            raise ValueError("Invalid Wi-Fi credentials")
        return data

    ssid = field(config["ssid"], 32)
    password = field(config["password"], 64)
    if (
        not ssid
        or len(password) < 8
        or (
            len(password) == 64
            and not all(c in b"0123456789abcdefABCDEF" for c in password)
        )
    ):
        raise ValueError("Invalid Wi-Fi credentials")
    object_key = nb.read_key(config["object_key"], "object key")
    catalog_key = nb.read_key(config["catalog_key"], "catalog key")
    if object_key == catalog_key:
        raise ValueError("Use separate session and catalog keys")
    # Native installer still enforces its backup and device-key checks.
    backup = bytes.fromhex(config.get("backup_sha256", "00" * 32))
    chip = config["device_key"]
    if not 0 <= chip <= 65535 or len(backup) != 32 or not 1 <= config["port"] <= 65535:
        raise ValueError("Invalid device binding")
    return struct.pack(
        "<16sIH33s65s32s32sI32s",
        b"FM1-NATIVE-V1",
        int(IPv4Address(config["host"])),
        config["port"],
        ssid,
        password,
        object_key,
        catalog_key,
        chip,
        backup,
    )


def build_fetch(work, dock, kura, installer, rf_copy=None):
    if (
        not 228 <= len(installer) <= 0x10000
        or not installer.startswith(nb.ENTRY_PREFIX)
        or installer[-8:-4] != b"APP1"
        or installer[-2:] != b"\x01\x01"
        or int.from_bytes(installer[-4:-2], "little") != crc_hqx(installer[:-8], 0)
    ):
        raise ValueError("Not a valid native FM-1 APP1")
    marker = b"FM1-NATIVE-V1".ljust(16, b"\0") + bytes(204)
    if installer.count(marker) != 1:
        raise ValueError("Use an unpaired native installer")
    digest = sha256(installer).digest()
    name = "fm1m-" + digest.hex()[:24]
    calibration = (
        f"static const uint8_t stage_rf_copy[100] = {nb.c_bytes(rf_copy)};\n"
        "#define STAGE_RF_COPY stage_rf_copy\n" if rf_copy is not None else ""
    )
    work.mkdir()
    (work / "stage_config.h").write_text(
        "struct stage_pair {char marker[16]; uint32_t ip; uint16_t port; char ssid[33],password[65]; "
        "uint8_t object_key[32],catalog_key[32]; uint32_t device_key; uint8_t backup_sha[32];};\n"
        '_Static_assert(sizeof(struct stage_pair)==220,"pairing layout");\n'
        f'#define STAGE_OBJECT "{name}"\n#define STAGE_BYTES {len(installer)}u\n'
        f"#define STAGE_PAIR_AT {installer.index(marker)}u\n"
        f"static const uint8_t stage_hash[32]={nb.c_bytes(digest)};\n"
        + calibration
    )
    (work / "ble_rf_tables.h").write_bytes(
        (nb.PLATFORM / "hal/ble_rf_tables_v15.h").read_bytes()
    )
    port = dock / "modules/kura"
    headers = (
        work,
        port,
        dock / "firmware/hal",
        dock / "firmware/src/ble",
        kura / "include",
        kura / "ports/fm1",
    )
    extra = (
        nb.PLATFORM / "src/libc.c",
        kura / "core/object_client.c",
        port / "kura_auth.c",
        kura / "ports/fm1/object_io.c",
        nb.build_radio_source(port, work),
        dock / "firmware/src/ble/ble_vm.c",
    )
    old = nb.OUT
    try:
        nb.OUT = work
        blob = nb.compile_image(
            "fetch",
            nb.ROOT / "firmware/packed/wifi.c",
            0x01C20000,
            "netboot.ld",
            headers,
            extra,
            ["-flto"],
            end=0x01C30000,
        )
    finally:
        nb.OUT = old
    return blob, name
