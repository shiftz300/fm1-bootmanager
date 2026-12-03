# fm1-bootmanager

A standalone firmware picker for the M‑VAVE FM-1. The first milestone is an emulator prototype that selects and boots independent pi32v2 applications from an image catalog. The host can also stage one image from a Kura file catalog and launch it in the emulator. Firmware can link the Kura object client independently of the manager. On-device firmware delivery remains a separate milestone.

![The FM-1 boot menu displaying the Wave Test and Grid Test firmware cards](docs/boot-menu.png)

Turn **SELECT** or **PRESETS** to move between firmware cards. Press **SEL** to boot the selected image. Hold **HOME** during the brief startup window to stay in the manager. By default a cold start opens the menu. The two example applications also return to the menu when **HOME** is pressed.

## Build and run

Set `JIELI_TOOLCHAIN` to a pi32v2 toolchain directory containing `pi32v2/bin/{clang,ld}` and `common/bin/{objcopy,objdump}`. The prototype was built with the native pi32v2 LLVM 23.1.6-2 toolchain and tested with fm1-live 0.5.1.

```sh
python3 tools/build.py --demo
fm1-live --bin build/fm1-bootmanager_xip.bin
python3 tests/emulator_test.py /path/to/fm1-live
```

`--demo` links two independent applications at different addresses and emits each as a separate `.bin`. The emulator image contains the manager, directory and both applications. Add an application built for a different free address with `--image "Name" XIP app.elf`. The packer checks the executable's pi32v2 ELF entry and load sections. For a prepared raw image, use `--bin "Name" XIP app.bin`. A raw image must already be linked or adapted for the declared address. Its startup prefix and CRC cannot prove its relocation or hardware compatibility.

```sh
python3 tools/build.py --bin "Wave Test" 0x02020000 build/wave-test.bin \
    --bin "Grid Test" 0x02040000 build/grid-test.bin
```

## Offline startup and fallback

`python3 tools/build.py --demo --autoboot "Grid Test"` preselects a local firmware for cold boot. The boot manager checks the images and the selection before handing off. Hold **HOME** during power-on to open the menu. A watchdog reset returns to the picker, and a software reboot from the firmware opens the menu. A firmware that stalls with its watchdog disabled needs a power cycle with **HOME** held.

Run `python3 tools/boot_probe.py build/fm1-bootmanager_xip.bin --live /path/to/fm1-live` to measure the first sustained LCD change in a 1 MiB simulated NOR. On a menu image add `--select-ms 1000` to start timing at SEL. The measurement includes a firmware's splash screen if it has one. Automatic boot is timed from the emulated SPL handoff. The probe measures display time on the emulated clock.

## Stage one firmware from Kura

This path runs on a computer. It uses Kura's existing POSIX KUD1 client, with up to six 1 KiB requests in flight. Build the demo first, then create a publication and save the catalog digest printed by the command.

```sh
python3 tools/kura_boot.py pack build/BOOT.FBK \
  --image "Wave Test" 0x02020000 0 build/wave-test.bin \
  --image "Grid Test" 0x02040000 1 build/grid-test.bin
```

Publish `BOOT.FBK` with Kura's file service. On a CYD with the file on its SD card, that can be `serve /BOOT.FBK` over the serial console. From a computer connected to the node's network, use the reported endpoint and the digest from the trusted publisher.

```sh
python3 tools/kura_boot.py list NODE_IP:9042 --kura /path/to/kura \
  --catalog-sha256 TRUSTED_CATALOG_SHA256
python3 tools/kura_boot.py stage NODE_IP:9042 "Grid Test" build/staged_xip.bin \
  --kura /path/to/kura --catalog-sha256 TRUSTED_CATALOG_SHA256 --cache build/cache
fm1-live --bin build/staged_xip.bin
```

The catalog checksum must come from the publisher through a trusted channel. It covers the whole index and the SHA-256 for each image. The client pins every range to the same Kura publication generation, verifies the selected image and reads no payload from other entries. The cache rechecks the saved bytes against that digest on each use. A hit still reads the catalog from Kura and skips fetching the firmware. The generated emulator image can run later offline.

For a repeatable comparison using the real Kura loopback file worker and a relay that adds 10 ms per reply:

```sh
python3 tests/kura_boot_test.py /path/to/kura --live /path/to/fm1-live
```

One run transferred a 256 KiB test image in 2.97 s with a one-request window and 0.51 s with the six-request window. SHA-256 verification took about 0.25 ms on the host. This measures transfer under synthetic latency. FM-1 association, radio throughput and onboard staging time still need hardware measurements.

## Update a staged image incrementally

Build the publication with `pack --incremental` to include SHA-256 hashes for each 4 KiB sector. Supply the previous staged XIP image with `stage --reuse build/previous_xip.bin` and choose a new output path. The host checks every reused sector against the trusted catalog and verifies the full reconstructed firmware before writing the new image. Older catalogs still support a full fetch.

`stage --autoboot` configures the staged firmware for offline startup. Use a base built by the current build tool. `stage --json` reports the connection, catalog, download, verification and image output times, plus the downloaded and reused byte counts.

## Design boundaries

- This build produces test images for the emulator. The device application has no installation command or network execution path. The host staging command writes an emulator image after verification.
- The manager runs at the normal SPL application entry. It requests a warm reset from the menu and consumes the request before handing control to an image. After a second reset, a consumed request leads back to the menu. The manager validates the directory bounds, image location and CRC before execution.
- The manager and catalog reserve the first 24 KiB of the app area. The directory is one 4 KiB sector at XIP `0x02005000`; its validated records can point to independent images in `[0x02006000, 0x0208D000)`. Rebuild emulator images with the current layout before staging from Kura. This is the emulator layout. It establishes neither a storage partition contract for third-party apps nor a hardware installation procedure.
- A future Kura catalog can enumerate more firmware than fits on the instrument. Before launch, stage the selected image into an explicit execution slot and verify its signed manifest, board target, link address and content digest against a device-owned trust key. KOW1 session authentication controls object access separately. Commit the launch record after validation and readback, and keep the SPL, upgrade path, factory trims and existing settings outside the staging range.
- Compatible firmware links the C object driver and opens its own Kura session. It reads pinned byte ranges and can atomically replace data objects. The same radio and authentication code used by fm1-dock is available to the firmware. See `docs/firmware-storage.md` in Kura for wiring and the main-loop API.

## References

- [M‑VAVE FM1 Open and the official SDK/Workbench](https://github.com/m-vave/fm1_open). Use the matching source and SDK for an adapter to the official firmware. The V14 build kit pins its Windows toolchain and describes backups and stock recovery.
- [JieLi AC791 development documentation](https://doc.zh-jieli.com/AC79/zh-cn/master/index.html). The chip SDK and its update flows are distinct from the FM-1's board-specific layout.
- [FM-1 developer wiki](https://sbegueria.github.io/fm1-dev-wiki/Getting-Started.html) and [fm1-emu](https://github.com/joakimeriksson/fm1-emu). Use these for board and emulator development. Real-device validation is still pending.
- [fm1-dock's previous boot-slot work](https://github.com/joakimeriksson/fm1-dock/pull/115). The earlier handoff is a reference for reset and recovery behavior. This project uses a separate manager and a multi-entry catalog. The board source and original license notices are in [platform/NOTICE.md](platform/NOTICE.md).
- [Kura v0.1.0 node API](https://github.com/shiftz300/kura/blob/v0.1.0/docs/node-api.md) and [object protocol](https://github.com/shiftz300/kura/blob/v0.1.0/docs/object-protocol.md).
