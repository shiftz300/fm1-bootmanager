# SLOOP 3.4.4 compact boot

The packer takes the original released SLOOP 3.4.4 JLFS area. It verifies its SHA-256, unpacks the original LZ4 RAM segment and encodes it with a reversible pi32v2 CALL filter and Upkr. The boot stub expands the stream directly into SLOOP's original SRAM destination and verifies the restored CRC32 before calling its normal entry. The factory bank starts at area offset `0x45400`. The XIP program, bank, project addresses and number of sample slots stay in place.

## Build the offline image

Use the same pi32v2 toolchain as the manager. The packer runs on the development computer. The FM-1 runs the decoder from NOR and boots without Kura.

```sh
cargo install --locked --git https://github.com/exoticorn/upkr --rev a9e56d9d50d1f64cab7590f2c584a12b173e7715 upkr
export JIELI_TOOLCHAIN=/path/to/jieli-toolchain
python3 tools/compact_sloop.py sloop3-3.4.4.area sloop3-compact.area
```

The packer creates a new plaintext application area for m-bootloader. It reports the contiguous space available before the factory bank. The download length stays at 474,838 bytes because the bank retains its file offset. The 89,685-byte RAM stream expands to 145,404 bytes. Regular installation still follows the [native installation procedure](native-install.md).

## Build the wireless entry for development

```sh
python3 tools/compact_sloop.py sloop3-3.4.4.area sloop3-paired.area \
  --dock ../fm1-dock --kura ../kura \
  --installer ../fm1-bootmanager-website/public/fm1/native-installer.app1 \
  --config ./device.json
```

Use the device's launcher pairing JSON with `host`, `port`, `ssid`, `password`, `object_key`, `catalog_key` and integer `device_key`. The optional `backup_sha256` is the native installer's current-NOR backup check. The personalized area contains credentials and belongs to that device. Publish the **unmodified** APP1 file to Kura under the object name printed by the packer.

On power-up the two key LEDs flash for 150 ms. Holding HOME and EDIT through that window and releasing both selects the compact wireless stage. The stage reads the FM-1's RF calibration, connects to Kura, checks the fetched APP1 against the full build-time SHA-256 and passes it the device's pairing. On failure it resets. All other key combinations take the offline SLOOP path. The full directory and installation UI reside in the fetched APP1. An unmodified native replacement image can still overwrite the resident entry. The wireless stage requires hardware verification.

## Reproduce the emulator checks

```sh
python3 tests/compact_sloop_test.py sloop3-3.4.4.area \
  --emu-source /path/to/fm1-emulator \
  --dock ../fm1-dock --kura ../kura \
  --installer ../fm1-bootmanager-website/public/fm1/native-installer.app1
```

The test checks both JLFS records, byte identity of mapped code and samples, all restored RAM bytes at handoff, rejection of a damaged stream, note output and the post-run project region against stock. The paired build also exercises HOME alone, EDIT alone and HOME + EDIT, verifies the wireless stage in SRAM and observes both key LEDs. Emulated time ends at transfer of control. Physical Wi-Fi association and transfer need an FM-1 and Kura.
