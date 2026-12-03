# fm1-bootmanager

A standalone firmware picker for the M‑VAVE FM-1. The first milestone is an emulator prototype that selects and boots independent pi32v2 applications from an image catalog. Kura network delivery and firmware-side access to Kura objects are the next milestones.

![The FM-1 boot menu displaying the Wave Test and Grid Test firmware cards](docs/boot-menu.png)

Turn **SELECT** or **PRESETS** to move between firmware cards. Press **SEL** to boot the selected image. Hold **HOME** during the brief startup window to stay in the manager. On a cold start the menu is always shown. The two example applications also return to the menu when **HOME** is pressed.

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

## Design boundaries

- This build produces test images for the emulator. The initial implementation has no installation command or remote execution path.
- The manager runs at the normal SPL application entry. It requests a warm reset from the menu and consumes the request before handing control to an image. After a second reset, a consumed request leads back to the menu. The manager validates the directory bounds, image location and CRC before execution.
- The local directory is one 4 KiB sector at XIP `0x0201F000`; its validated records can point to independent images in `[0x02020000, 0x0208D000)`. This is the emulator layout. It establishes neither a storage partition contract for third-party apps nor a hardware installation procedure.
- A future Kura catalog can enumerate more firmware than fits on the instrument. Before launch, stage the selected image into an explicit execution slot and verify its signed manifest, board target, link address and content digest against a device-owned trust key. KOW1 session authentication controls object access separately. Commit the launch record after validation and readback, and keep the SPL, upgrade path, factory trims and existing settings outside the staging range.
- Runtime Kura access belongs in a versioned client library linked into firmware that adopts it. A firmware may implement remote data reads and writes under its own keys. Running a native firmware hands control of the peripherals and memory to that firmware, so a live manager-side driver cannot be assumed to survive the handoff.

## References

- [M‑VAVE FM1 Open and the official SDK/Workbench](https://github.com/m-vave/fm1_open). Use the matching source and SDK for an adapter to the official firmware. The V14 build kit pins its Windows toolchain and describes backups and stock recovery.
- [JieLi AC791 development documentation](https://doc.zh-jieli.com/AC79/zh-cn/master/index.html). The chip SDK and its update flows are distinct from the FM-1's board-specific layout.
- [FM-1 developer wiki](https://sbegueria.github.io/fm1-dev-wiki/Getting-Started.html) and [fm1-emu](https://github.com/joakimeriksson/fm1-emu). Use these for board and emulator development. Real-device validation is still pending.
- [fm1-dock's previous boot-slot work](https://github.com/joakimeriksson/fm1-dock/pull/115). The earlier handoff is a reference for reset and recovery behavior. This project uses a separate manager and a multi-entry catalog. The board source and original license notices are in [platform/NOTICE.md](platform/NOTICE.md).
- [Kura v0.1.0 node API](https://github.com/shiftz300/kura/blob/v0.1.0/docs/node-api.md) and [object protocol](https://github.com/shiftz300/kura/blob/v0.1.0/docs/object-protocol.md).
