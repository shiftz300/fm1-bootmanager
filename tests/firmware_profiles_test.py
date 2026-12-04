# SPDX-License-Identifier: GPL-3.0-only
import hmac
import json
import struct
import sys
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import firmware_profiles as profiles
import import_firmware


def project(sequence):
    return b"GBPJ\x11" + bytes([sequence]) * 32


def write_bank(snapshot, bank, sector, sequence):
    offset = bank * profiles.PROJECT_BANK_BYTES + sector * profiles.SECTOR_BYTES
    data = project(sequence)
    header = struct.pack("<4sIII4B", b"GBP3", sequence, len(data), zlib.crc32(data), 0, sector, 0, 0)
    snapshot[offset:offset + len(header) + 4] = header + struct.pack("<I", zlib.crc32(header))
    offset += profiles.PAGE_BYTES
    snapshot[offset:offset + len(data)] = data
    return offset


class SavedProjectTest(unittest.TestCase):
    def test_newest_complete_copy(self):
        snapshot = bytearray(b"\xff" * profiles.PROJECT_REGION_BYTES)
        write_bank(snapshot, 1, 2, 3)
        newer = write_bank(snapshot, 0, 5, 4)
        self.assertEqual(profiles.saved_project(snapshot), (4, project(4)))
        snapshot[newer + 12] ^= 0x80
        self.assertEqual(profiles.saved_project(snapshot), (3, project(3)))

    def test_full_nor_and_empty_banks(self):
        flash = bytearray(b"\xff" * profiles.NOR_BYTES)
        with self.assertRaisesRegex(ValueError, "No complete"):
            profiles.saved_project(flash)
        banks = flash[profiles.PROJECT_START:profiles.PROJECT_START + profiles.PROJECT_REGION_BYTES]
        write_bank(banks, 0, 0, 1)
        flash[profiles.PROJECT_START:profiles.PROJECT_START + len(banks)] = banks
        self.assertEqual(profiles.saved_project(flash), (1, project(1)))


class GroupedProfileTest(unittest.TestCase):
    def test_authenticates_profile_and_binds_grouped_assets(self):
        key = bytes(range(32))
        image = b"release bytes"
        payload = {
            "id": "demo",
            "schema": profiles.PROFILE_SCHEMA,
            "firmware": {"key": "fm1i-demo", "bytes": len(image), "sha256": profiles.sha256(image)},
            "thumbnail": {"key": "fm1c-demo"},
        }
        with TemporaryDirectory() as temp:
            manifest = Path(temp) / "profile"
            file = Path(temp) / "image"
            file.write_bytes(image)
            tag = hmac.digest(key, profiles.canonical(payload), "sha256").hex()
            manifest.write_text(json.dumps({"profile": payload, "hmac_sha256": tag}))
            verified = profiles.signed_profile(manifest, "demo", key)
            profiles.check_asset(verified["firmware"], file)
            with self.assertRaisesRegex(ValueError, "requested ID"):
                profiles.signed_profile(manifest, "other", key)
            file.write_bytes(b"X" + image[1:])
            with self.assertRaisesRegex(ValueError, "integrity"):
                profiles.check_asset(verified["firmware"], file)
            payload["firmware"]["key"] = "fm1i-other"
            manifest.write_text(json.dumps({"profile": payload, "hmac_sha256": tag}))
            with self.assertRaisesRegex(ValueError, "authentication"):
                profiles.signed_profile(manifest, "demo", key)


class OriginalImageImportTest(unittest.TestCase):
    def test_ram_target_rejects_nor_and_paired_xip_before_creating_output(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "original"
            source.write_bytes(b"release lookup fixture")
            out = Path(temp) / "result"
            args = SimpleNamespace(image=source, output=out, target="ram")
            for name, fmt, reason in (("jangada", "fwsc", "no standalone RAM port"),
                                      ("sloop3-3.4.4", "area", "requires its matching NOR")):
                profile = profiles.load_profile(import_firmware.PROFILES / (name + ".json"))
                with self.subTest(name=name), patch.object(import_firmware, "identify", return_value=(fmt, profile)):
                    with self.assertRaisesRegex(ValueError, reason):
                        import_firmware.generate(args)
                    self.assertFalse(out.exists())

    def test_identifies_releases_by_content(self):
        self.assertEqual(import_firmware.identify(import_firmware.DRUMLAB_APP_SHA256)[0], "app-bin")
        self.assertEqual(import_firmware.identify(import_firmware.sloop3_boot.AREA_SHA256)[0], "area")
        stock = profiles.load_profile(import_firmware.PROFILES / "mvave-v16.json")
        self.assertEqual(import_firmware.identify(stock["boot"]["sha256"]), ("fwsc", stock))
        with self.assertRaisesRegex(ValueError, "No adapter"):
            import_firmware.identify("00" * 32)

    def test_native_and_install_imports_share_the_same_original_object(self):
        key = bytes(range(32))
        image = b"a unit test FWSC fixture"
        release = {
            "id": "demo", "title": "Demo", "boot": {"method": "native-fwsc", "sha256": profiles.sha256(image)},
            "persistence": None,
        }
        with TemporaryDirectory() as temp:
            original = Path(temp) / "image-with-unrelated-extension.bin"
            original.write_bytes(image)
            config = Path(temp) / "node.json"
            config.write_text(json.dumps({"catalog_key": key.hex()}))
            keys = set()
            for target in ("native", "install"):
                with self.subTest(target=target):
                    output = Path(temp) / target
                    args = SimpleNamespace(image=original, output=output, target=target, node_config=config,
                                           artwork=None, sloop_launcher=None)
                    with patch.object(import_firmware, "identify", return_value=("fwsc", release)):
                        import_firmware.generate(args)
                    manifest, = (output / "kura").glob("fm1p-*")
                    published = profiles.signed_profile(manifest, manifest.name[5:], key)
                    self.assertEqual(published["id"], "demo")
                    self.assertEqual(published["boot"]["method"], "native-fwsc")
                    self.assertIsNone(published["thumbnail"])
                    self.assertEqual((output / "firmware.fwsc").read_bytes(), image)
                    firmware_key = published["firmware"]["key"]
                    profiles.check_asset(published["firmware"], output / "kura" / firmware_key)
                    keys.add(firmware_key)
                    self.assertFalse((output / "catalog-entry.json").exists())
                    with self.assertRaises(FileExistsError):
                        import_firmware.generate(args)
            self.assertEqual(len(keys), 1)


if __name__ == "__main__":
    unittest.main()
