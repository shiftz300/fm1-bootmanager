# fm1-bootmanager

A standalone firmware picker for the M‑VAVE FM-1. The offline picker boots independent pi32v2 applications from XIP. The network picker loads a firmware directory from Kura and boots the selected image directly from SRAM. Firmware can link the Kura object client independently of the manager.

![The FM-1 boot menu displaying the Wave Test and Grid Test firmware cards](docs/boot-menu.png)

Turn **SELECT** or **PRESETS** to move between firmware cards. Press **SEL** to boot the selected image. By default, a cold start boots the first firmware in the build. Hold **HOME + EDIT** while powering on to open the picker. The two example applications also return to the menu when **HOME** is pressed.

## Install original firmware for offline use

The [native installer](docs/native-install.md) installs original FM-1 packages, SLOOP application areas and standalone RAM firmware into their normal on-device layout. The Kura firmware picker runs in SRAM during installation. Normal cold boot runs the installed application with Kura disconnected. The [sealed catalog](docs/native-install.md#switching-between-different-native-layouts) adds cross-layout switching through HOME + EDIT and saves the outgoing NOR to Kura before installing.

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

`python3 tools/build.py --demo --autoboot "Grid Test"` preselects a local firmware for cold boot. The boot manager checks the images and the selection before handing off. Hold **HOME + EDIT** during power-on to open the menu. A watchdog reset returns to the picker, and a software reboot from the firmware opens the menu. A firmware that stalls with its watchdog disabled needs a power cycle with **HOME + EDIT** held.

Run `python3 tools/boot_probe.py build/fm1-bootmanager_xip.bin --live /path/to/fm1-live` to measure the first sustained LCD change in a 1 MiB simulated NOR. On a menu image add `--select-ms 1000` to start timing at SEL. The measurement includes a firmware's splash screen if it has one. Automatic boot is timed from the emulated SPL handoff. The probe measures display time on the emulated clock.

## Boot firmware from Kura into RAM

The launcher opens the Kura firmware directory in cover view at startup. Turn **SELECT** to choose a firmware and **PRESETS** to change sections. Crossing a page boundary fetches the next page. **EDIT** switches between the six-item list and the selected firmware's large cover. **SEL** downloads and boots a RAM entry. A **[NOR]** entry shows a USB installation hint on hardware.

- **Setting** opens Wi-Fi settings. **Connect** connects or reconnects using the launcher's configured network. **Back** or **HOME** returns to the firmware list and reloads the directory.
- **Restart** reboots the FM-1. The included tone example also reboots on **HOME**.

Turn the encoder past the last firmware to reach the bottom actions, or press **HOME** to move there directly from any page. **HOME** returns focus to the firmware list from the bottom actions and cancels an active transfer.

The launcher downloads only the selected firmware, directly into SRAM at `0x01C0F000`. The window ends before the board's boot info, mailbox and interrupt vectors at `0x01C7FD50`. The maximum initialized image is **462,160 bytes (451.33 KiB)**, plus a 64-byte network header. The first 60 KiB hold live loader state during transfer. After handoff, the target initializes its own low SRAM code, data, buffers and stacks. See the [FM-1 memory map](https://sbegueria.github.io/fm1-dev-wiki/Memory-Map.html) and the community [APP1 specification](https://github.com/jvitkauskas/m-bootloader/blob/main/docs/SPEC.md#118-ram-apps) for the board layout and the separate RAM app ABI.

The paged KRC2 directory is one Kura object with a 56-byte header and 560-byte pages. Each page holds up to six entries and fits in one KOW1 range request. The format allows up to 179,754 entries within Kura’s 16 MiB object limit. HMAC-SHA-256 authenticates the header and binds each page to its index and publication. The loader pins page reads to one Kura generation. Returning from **Setting** loads the current directory generation. Older KRC1 directories are still readable. Repack and publish them as KRC2 to fetch pages on demand.

Before jumping, the launcher checks the selected image against its directory entry, board, ABI, RAM bounds and payload SHA-256. KRB1 targets link for SRAM using the included board support. A standalone KRB1 RAM boot performs zero NOR erase or program operations.

### Shared NOR launcher

Install the personalized **fm1-bootmanager.area** once using m-bootloader's MIDI mode and M-Flasher. The website prepares it under **下载通用启动器 .area**. Publish SLOOP 3.4.4 (**通用启动器 · NOR 缓存**) to the Kura SD card and select it on the FM-1. A previous hybrid installation needs this one-time launcher change. The same launcher can run standalone RAM entries from the **fm1-shared** catalog.

The resident application has 60 KiB at physical NOR offsets `[0x4000, 0x13000)`. A separate 4 KiB sector at `0x13000` stores an authenticated local installation record. The next 400 KiB, `[0x14000, 0x78000)`, cache verified XIP code and read-only assets. On SEL, the launcher hashes each listed extent and retrieves it only if its contents differ. It updates changed 4 KiB sectors and verifies the mapped bytes before handoff. After an interrupted update, selecting the firmware again repairs differing sectors. For SLOOP the launcher remembers the signed selection and fetches its RAM payload from Kura automatically on later boots. For KRB2 packages whose RAM payload fits in the sectors left between their XIP extents, or standalone KRB1 firmware up to 400 KiB, SEL installs the complete RAM payload in these sectors and commits an authenticated record after readback. On the next boot, the installed firmware starts automatically with no network discovery. To change firmware, hold **HOME + EDIT** at power-on, then release both keys to open the Kura directory. An empty slot opens the directory automatically. One complete local installation is retained. A torn record or a payload with the wrong SHA cannot boot. SLOOP retains its sample bank address and the FM6, SYN and project banks following the slot. Other XIP firmware requires a profile targeting this region and compatible save addresses.

`python3 tools/import_firmware.py ORIGINAL.area OUTPUT --target shared` generates the KRB2 package for the pinned SLOOP release using Git and Python. The release adapter also runs by default for this input. For source reproduction, see [the shared-slot adapter](docs/sloop-shared.md). Exercise the encrypted flash model and two XIP guests with `python3 tests/shared_nor_test.py --dock DOCK --kura KURA --emu-source FM1_EMU --sloop-area ORIGINAL.area` using the SPI DMA emulator patch below.

### Legacy paired SLOOP 3.4.4 boot

`tools/sloop3_boot.py` prepares a hybrid image from the original plaintext SLOOP 3.4.4 release `.area`. The boot manager occupies part of the space previously used by SLOOP's compressed RAM program. SLOOP's XIP code, tables and factory sample bank stay at their original addresses. Selecting SLOOP fetches its original RAM program from Kura and hands off through a small entry stub that supplies SLOOP's expected clock argument.

```sh
python3 tools/sloop3_boot.py /path/to/sloop3-3.4.4.area build/sloop3 \
  --config /path/to/node.json --dock /path/to/fm1-dock --kura /path/to/kura
```

The command writes `sloop3-hybrid.area` (plaintext application area), `sloop3-344` (KRB1 object) and `fm1-sloop3` (authenticated Kura directory by default). Publish the RAM object before the directory with the object client. The application area stays local to the device. This build is specific to the pinned 3.4.4 release. The split has been exercised with the emulator's 1 MiB NOR model and local Kura object server. On an FM-1 015 with UC25HQ80 flash, the hybrid launcher retrieved the signed catalog over Wi-Fi and booted SLOOP 3.4.4 from Kura. The host enumerated the running firmware as `FM-1 SLOOP 3`.

For an emulator build, pass `--local-emu` to generate a mailbox address alongside the area. Use the native preview executable with the area, mailbox address, Kura endpoint and the trailing `--sloop3` flag. The preview then retains the original SLOOP XIP window while tracking the relocated manager independently.

### Build and publish

Use Kura v0.2.0, set `JIELI_TOOLCHAIN`, and use an FM1 Dock source tree containing the Kura radio port in `modules/kura`. Build the included tone example and another RAM application built around the same FM-1 platform entry points.

```sh
python3 tools/netboot.py target
python3 tools/netboot.py target --source /path/to/other.c --output build/netboot/other.krb
```

Generate a 32-byte catalog key for the publisher and launcher, for example with `openssl rand -hex 32`. In zsh, use `read -rs FM1_CATALOG_KEY && export FM1_CATALOG_KEY` to set the publisher key through hidden input. Set `KURA_OBJECT_KEY` separately to the active Kura object session key for uploads. Build the directory with each entry's display title, object key and local KRB1 file. Publish the firmware objects before the directory. Use new object keys for new firmware versions so existing directory snapshots can still resolve their entries.

```sh
python3 tools/netboot.py catalog build/netboot/catalog.krc \
  --image "RAM Tone" ram-tone-v1 build/netboot/tone.krb \
  --image "Other Firmware" other-v1 build/netboot/other.krb
kura-object NODE_IP:9042 put ram-tone-v1 build/netboot/tone.krb
kura-object NODE_IP:9042 put other-v1 build/netboot/other.krb
kura-object NODE_IP:9042 put fm1-catalog build/netboot/catalog.krc
```

Build the launcher once with the directory object name. To update the menu later, publish the new firmware objects and replace that directory using the same publisher key. Open **Setting** and return to refresh the list.

```sh
python3 tools/netboot.py launcher --catalog fm1-catalog \
  --kura /path/to/kura --dock /path/to/fm1-dock --config /path/to/netboot.json
```

The launcher JSON includes `host` (node IPv4 address), `port`, WPA2 `ssid` and `password`, `object_key` (Kura session key) and `catalog_key` (publisher key). Both keys use 64 hex digits. Keep the JSON, generated headers and Wi-Fi launcher private because they contain the keys and credentials. If the Kura node issues a different session key, rebuild this launcher using that key. The hardware profile produces `build/netboot/wifi/fm1-netboot.xip` and a linker map at `build/netboot/loader-wifi/app.map`. The standalone Wi-Fi launcher has a 48 KiB NOR budget, including per-unit RF calibration. It leaves audio initialization to the launched firmware and uses the board’s USB download mode for rescue. On an FM-1 015 with UC25HQ80 flash, its SLOOP 3.4.4 hybrid build joined WPA2, obtained a DHCP lease, and read the signed catalog from Kura over Wi-Fi.

The earlier single-image launcher is available as `launcher build/netboot/tone.krb --kura ... --dock ... --config ...`. Its JSON specifies `object` and its build pins one image's header digest.

For a device whose factory RF records have been erased, the private launcher JSON can include `rf_calibration_copy`, the 100-byte Dock RF copy from that same unit encoded as hex. The launcher checks the factory records first and validates both checksums before using a backup. The browser template contains no unit calibration.

### Firmware profiles and saved projects

The publisher groups each firmware's image, cover and signed profile in `KURA/firmware/<id>/` on the SD card. The three KOW1 keys are `fm1i-<id>`, `fm1c-<id>` and `fm1p-<id>`. A profile describes the boot method, verifies the image and cover by SHA-256, and is authenticated by the catalog key. For a KRB1 entry, use `fm1i-<id>` as its object name in the existing paged catalog. Older catalog entries can still use the manifest-derived `icon-…` key.

```sh
python3 tools/firmware_profiles.py bundle profiles/firmware/sloop3-3.4.4.json \
  build/sloop3/sloop3-344 /path/to/cover.png build/sloop3-bundle
python3 tools/firmware_profiles.py publish sloop3-344 build/sloop3-bundle \
  --node-config /path/to/node.json
```

### Import an original firmware file

```sh
python3 tools/import_firmware.py /path/to/drumlab.fwsc build/drumlab-import
```

Boot Manager identifies the release by SHA-256 and writes the firmware and its profile to a new directory. The supported inputs and outputs are:

| Original file | Generated firmware |
|---|---|
| Drumlab 1.0.0-graduationday FWSC or its exact application BIN | KRB1 RAM port. Set `JIELI_TOOLCHAIN` once. The importer downloads and verifies the pinned upstream source archive, or uses `--drumlab-source` with the same archive for offline builds. Use `--target native` with the full FWSC to retain the original simulator package. |
| SLOOP 3.4.4 beta `.area` | KRB2 shared NOR image by default. Select `--target hybrid` for the KRB1 hybrid RAM image. The profile records the required resident XIP ranges. To generate the paired area and its single-entry catalog, add `--sloop-launcher local` with `--node-config`, `--dock` and `--kura`. Use `wifi` for the hardware launcher configuration. |
| M‑VAVE V16/V15, Clipper, X0X, Jangada and FRASIL FWSC releases pinned in `profiles/firmware/` | Original FWSC and a native simulator profile. |

Use `--target ram` to require a standalone KRB1. For example, `python3 tools/import_firmware.py drumlab.fwsc build/drumlab-ram --target ram` rebuilds the port from its pinned source. An unsupported release or an image requiring resident XIP exits before creating the output directory.

#### Standalone RAM port results

The FM-1 can receive 462,160 payload bytes at `0x01c0f000`. After handoff, the application can also use lower SRAM. Code, constants, writable data, audio buffers and stacks must fit together below the board data at `0x01c7fd50`.

| Pinned release | Result of standalone conversion |
|---|---|
| Drumlab 1.0.0-graduationday | 196,740-byte KRB1 including its 64-byte header. Local settings and projects last for the session. |
| [Clipper 1.3.1](https://github.com/isod89/clipper-fm1/tree/7bc15a950a8b3fd51aec280514905448e4faaf1b) | SRAM link exceeds capacity by 411,132 bytes. The wavetable spectra alone occupy 131,072 bytes. |
| [X0X 1.3.1](https://github.com/charlesvestal/fm1-x0x/tree/37dbb026c7445a04f01b1c77e23fbdf8d362450e) | Exceeds capacity by 345,856 bytes. The delay line uses 176,400 bytes and the two built-in breaks use 110,250 bytes together. |
| [Jangada 1.0.1](https://github.com/zednaked/jangada/tree/46e6c2c2ed94b609918aa6f5f7381fac915ffc45) | Exceeds capacity by 330,776 bytes. The delay line uses 131,072 bytes and the factory sample bank uses 124,650 bytes. |
| [FRASIL 3.4.1](https://github.com/styvesgoupil/frasil/tree/dd3cd7d11ce16b1cf345daf6b8d06a9cc7d31697) | Exceeds capacity by 271,828 bytes. Its runtime pool occupies 338,476 bytes. |
| M-VAVE V15 / V16 | The extracted application binaries occupy 581,564 / 597,928 bytes respectively, before runtime buffers. The available release packages contain binaries; a RAM link requires relocatable code. |

The four source trials used pi32v2 LLVM 23.1.6, `-Oz -flto -fdata-sections` for the C units and `--gc-sections -e _start` at link time. For the fit test, the linker packed the upstream application's sections into one 523,600-byte region starting at `0x01c00000`, with no space deducted for stacks or loader staging. The reported overflows are lower bounds for those builds. Shortening the launcher or compressing the transfer alone cannot close these runtime deficits.

With `--node-config` or `FM1_CATALOG_KEY`, the importer also writes signed objects under `kura/`. `--artwork` attaches an optional cover. The signed profile records a content-based publication ID so a new build can have its own object names while the firmware retains its save identity. For KRB1, `catalog-entry.json` identifies the image and its manifest for inclusion in a multi-entry catalog. The signed export generates a single-entry catalog named `fm1-shared` for shared NOR, `fm1-sloop3` for legacy hybrid SLOOP, or `fm1-import` for standalone RAM. The importer writes local files. To publish, use `firmware_profiles.py publish` with the publication ID shown in the signed profile filename, then publish the intended catalog. Merge the entry into the appropriate existing catalog when adding a firmware to a populated card.

### Open the SD card library in the macOS simulator

The website writes a signed `fm1-sim` catalog and 128×128 covers alongside the release objects. To open the entire library on a paired Kura board, build the native frontend, set `JIELI_TOOLCHAIN`, and run:

```sh
python3 tools/preview_library.py --node-config node.json --sloop-area sloop3-3.4.4.area \
  --dock /path/to/fm1-dock --kura /path/to/kura --cache /path/to/local-cache \
  --native 'build/netboot/native/FM-1 Netboot.app/Contents/MacOS/fm1-netboot'
```

Use the unmodified SLOOP 3.4.4 area for the resident XIP region. The preview reads the signed catalog and its covers from the board. Left/right selects firmware, up/down changes section, Tab switches view, and Return activates the selection. Selecting a `[NOR]` row opens an original FWSC in a separate simulator window. These packages are downloaded from the board and cached by their verified SHA-256. The physical FM-1 continues to use its RAM and SLOOP boot catalogs.

### Original FWSC packages in the native simulator

The `native-fwsc` profiles pin M‑VAVE V16 and V15, Clipper 1.3.1, X0X 1.3.1, Jangada 1.0.1, Drumlab 1.0.0-graduationday and FRASIL 3.4.1. Use the unmodified upstream package and the same `bundle` and `publish` commands. These packages rely on NOR XIP and the package's boot parameters. The macOS simulator boots the verified package with its 1 MiB NOR and 512 KiB main SRAM model. Physical FM‑1 netboot still uses KRB1 RAM and hybrid targets.

```sh
python3 tools/netboot_native.py --emu-source /path/to/fm1-emu --build-only
python3 tools/firmware_profiles.py play mvave-v16 --node-config /path/to/node.json \
  --native 'build/netboot/native/FM-1 Netboot.app/Contents/MacOS/fm1-netboot'
```

`play` authenticates the profile, downloads the firmware from Kura, verifies its SHA-256 and opens the simulator. Use `--check` for a headless screen and audio smoke test.

### Install an original FWSC from Kura

`--target install` prepares a recognized original FWSC for installation. The CYD stores and serves the original package. Boot Manager verifies the downloaded package on the computer and passes it to M-Flasher, which previews the flash changes and asks for confirmation over USB. The simulator and installer can use the same original package already published in Kura.

```sh
python3 tools/import_firmware.py /path/to/original.fwsc build/install --target install \
  --node-config /path/to/node.json
python3 tools/firmware_profiles.py publish PUBLICATION_ID build/install/kura \
  --node-config /path/to/node.json
python3 tools/firmware_profiles.py install PUBLICATION_ID --node-config /path/to/node.json
```

Use the `Publication` ID printed by the import command. Connect the FM-1 in USB download mode before running the install command. On macOS use `--flasher /Applications/M-Flasher.app/Contents/MacOS/M-Flasher` if the executable is outside `PATH`. Use `--export /path/to/verified.fwsc` to save the verified package for a separate installer. See [M-Flasher USB and confirmation instructions](https://github.com/jvitkauskas/m-flasher/blob/main/docs/usage.md).

### Drumlab from SRAM

Build a separate KRB1 port from the `v1.0.0-graduationday` source using the native JieLi toolchain. It keeps the original audio buffers and disables on-device NOR erase and program for this port. Projects and settings are session-only. The linker checks that the pools fit before the stacks and that the top of SRAM stays reserved for board state.

```sh
python3 tools/drumlab_ram.py /path/to/drumlab build/drumlab-ram.krb
python3 tools/firmware_profiles.py bundle profiles/firmware/drumlab-ram.json \
  build/drumlab-ram.krb /path/to/cover.png build/drumlab-ram-bundle
python3 tools/firmware_profiles.py publish drumlab-ram build/drumlab-ram-bundle \
  --node-config /path/to/node.json
```

Add `Drumlab RAM fm1i-drumlab-ram build/drumlab-ram.krb` as the three arguments to `netboot.py catalog --image` and publish the updated catalog. Press HOME once to dismiss Drumlab's initial guide before playing.

Set `FM1_CATALOG_KEY` as for catalog publishing. Upload the three files using their filenames as Kura object keys, publishing the directory after the referenced objects.

SLOOP saves the project using its own two-bank NOR protocol. To archive a saved copy, export **SLOOP 工程快照** from the native preview's File menu or use a local 1 MiB FM-1 flash dump. The host tool selects the newest project with valid header and data CRCs, uploads its native bytes and exports a standard `.s3p` that the SLOOP editor accepts.

```sh
python3 tools/firmware_profiles.py save profiles/firmware/sloop3-3.4.4.json \
  sloop3-project-banks.bin --name test --node-config /path/to/node.json
python3 tools/firmware_profiles.py export profiles/firmware/sloop3-3.4.4.json \
  test.s3p --name test --node-config /path/to/node.json
```

The snapshot contains only SLOOP's project banks when exported from the preview. Scintilla and CS-1 profiles currently describe boot and artwork. Their RAM host has no persistence adapter yet.

For SLOOP project saves in the native preview with fm1-emu 0.5.1, apply the [SPI0 DMA receive patch](patches/fm1-emu-0.5.1-spi0-dma.patch) in a separate fm1-emu checkout and pass that checkout via `--emu-source`. The original emulator models byte reads, while SLOOP uses DMA for NOR readback during saves.

### Publish firmware artwork

Each KRB1 image can have one artwork object. With Pillow installed, use the same publisher key as the directory:

```sh
python3 tools/netboot.py icon docs/artwork/scintilla.png build/netboot/community/scintilla.krb \
  --output build/netboot/community/scintilla.icn
```

Upload the resulting file with `kura-object put` under the object name printed by the command. The artwork is a 128×128 indexed image authenticated against the selected firmware's manifest. It is fetched only in the artwork view, and the format of the directory stays the same. The example images are firmware screenshots from [fm1-dock at 3ca25ae](https://github.com/joakimeriksson/fm1-dock/tree/3ca25aeeded48d57899fd2447aeeea964d8a67b6/docs/media).


### Verify in the emulator

```sh
python3 tools/netboot.py target
python3 tools/netboot.py launcher --catalog fm1-catalog \
  --kura /path/to/kura --dock /path/to/fm1-dock --usb-test
python3 tests/netboot_test.py --catalog-test --kura /path/to/kura \
  --emu-source /path/to/fm1-emu
```

The test uses a 71-entry directory and operates the simulated SELECT encoder and SEL button. It checks that moving within a page sends no request, crossing a boundary requests one new range, and an entry beyond 64 launches. It compares the selected payload in SRAM and all 1 MiB of NOR byte for byte, checks audio after the jump, and covers an empty directory, invalid header and page tags, a replaced image manifest, a modified payload and a legacy directory. It builds a small Cargo runner against fm1-emu 0.5.1 and uses emulated USB to feed responses generated by the Kura object server. Test launchers use fixed test keys. For a full-capacity boot test, add `--max-size` to the target command and `--skip-negative` to the test command. Wi-Fi timing needs a separate hardware measurement.

The single-image test uses the USB launcher built with the positional KRB1 argument and runs without `--catalog-test`. It can also use `--live /path/to/fm1-live` for a short scripted replay.

### Use the native macOS preview

With the same toolchain and a checkout of fm1-emu 0.5.1, run the AppKit preview:

```sh
python3 tools/netboot_native.py --kura /path/to/kura --dock /path/to/fm1-dock \
  --emu-source /path/to/fm1-emu
```

The native preview and paced USB tests share a hardware profile with a 240 MHz CPU, 512 KiB of main SRAM, 1 MiB of SPI NOR, timed LCD transfers and the emulator's strict instruction and flash-cache model. The profile removes the two exploratory RAM mappings shown to be unavailable as general-purpose SRAM by [FM-1 hardware probes](https://michaelaperry.github.io/MIKU-FM1/fm1-emu/fm1-emu-report.pdf#page=9). The launcher starts at XIP `0x02000120` with an exclusive end of `0x0200a000`. KRB1 payloads have at most 462,160 bytes in `[0x01c0f000, 0x01c7fd50)`; the rest of SRAM includes the launcher's staging state and the board's boot information and interrupt vectors. Native UDP uses the computer's network interface. Its timings cover the Kura server and the emulated firmware, while the FM-1 radio and association need a physical FM-1 measurement.

The window displays the LCD produced by the FM-1 emulator and drives its encoder and buttons. Scroll the display or press the arrow keys to select, **EDIT** or Tab to switch views, Return or **SEL** to choose an item, and Esc or **HOME** to go back. The 27 on-screen keys play F3 through G5. The physical computer key assignments from low to high are `Z S X D C F V B H N J M Q 2 W 3 E 4 R T 6 Y 7 U I 9 O`. You can hold several keys at once. The bar shows the local Kura endpoint, execution state and UDP request count.

This preview starts a temporary Kura object node on `127.0.0.1` with a 14-entry demo directory. It uses the same Kura object dispatcher and store as the CYD build, with a host filesystem shim. The emulator forwards the firmware's KOW1 packets over UDP through a development transport. The production launcher uses the FM-1's radio. The native preview displays the LCD and controls and plays the emulated stereo output through AVAudioEngine. Its check measures generated audio samples. Close the window to stop the local node. Append `--check` to verify startup, one range per page change and SRAM execution without opening a window.

To use an existing development node, run the same native command with `--node-config /path/to/node.json --catalog fm1-catalog`. The JSON needs `host`, `port`, `object_key` and `catalog_key`. The native preview reads the directory, artwork and images from that node. This mode skips the demo server and does not upload objects.


### Build and try community synthesizers

The community build links the Scintilla and CS-1 modules from fm1-dock with a standalone SRAM host. It uses their synth engines, factory presets and UI. Persistent settings and user patch saves are disabled in this host. Hold **HOME** for about one second on the FM-1 to return to the picker. In the native preview, **HOME** and Esc simulate the hold when a RAM firmware is running.

```sh
mkdir -p build/netboot/community
python3 tools/netboot.py community scintilla --dock /path/to/fm1-dock \
  --output build/netboot/community/scintilla.krb
python3 tools/netboot.py community cs1 --dock /path/to/fm1-dock \
  --output build/netboot/community/cs1.krb
python3 tools/netboot_native.py --kura /path/to/kura --dock /path/to/fm1-dock \
  --emu-source /path/to/fm1-emu \
  --firmware Scintilla build/netboot/community/scintilla.krb --artwork Scintilla docs/artwork/scintilla.png \
  --firmware CS-1 build/netboot/community/cs1.krb --artwork CS-1 docs/artwork/cs1.png
```

Publish the KRB1 files as Kura objects on the CYD SD card and publish a directory that references those objects. With one `--firmware` entry, the native preview's `--check` verifies the view switch, all 27 key-down and key-up events, and a chord on the selected SRAM synth.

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

Staged FBL2 images start the selected firmware automatically. `stage --autoboot` requires an autoboot-capable base. Use a base built by the current build tool. `stage --json` reports the connection, catalog, download, verification and image output times, plus the downloaded and reused byte counts.

## Design boundaries

- The offline build and host staging command produce emulator images. The separate network launcher reads a Kura directory and verifies the selected RAM image.
- The manager runs at the normal SPL application entry. It requests a warm reset from the menu and consumes the request before handing control to an image. After a second reset, a consumed request leads back to the menu. The manager validates the directory bounds, image location and CRC before execution.
- The manager and catalog reserve the first 24 KiB of the app area. The directory is one 4 KiB sector at XIP `0x02005000`; its validated records can point to independent images in `[0x02006000, 0x0208D000)`. Rebuild emulator images with the current layout before staging from Kura. This is the emulator layout. It establishes neither a storage partition contract for third-party apps nor a hardware installation procedure.
- Compatible firmware links the C object driver and opens its own Kura session. It reads pinned byte ranges and can atomically replace data objects. The same radio and authentication code used by fm1-dock is available to the firmware. See `docs/firmware-storage.md` in Kura for wiring and the main-loop API.

## References

- [M‑VAVE FM1 Open and the official SDK/Workbench](https://github.com/m-vave/fm1_open). Use the matching source and SDK for an adapter to the official firmware. The V14 build kit pins its Windows toolchain and describes backups and stock recovery.
- [JieLi AC791 development documentation](https://doc.zh-jieli.com/AC79/zh-cn/master/index.html). The chip SDK and its update flows are distinct from the FM-1's board-specific layout.
- [FM-1 developer wiki](https://sbegueria.github.io/fm1-dev-wiki/Getting-Started.html) and [fm1-emu](https://github.com/joakimeriksson/fm1-emu). Use these for board and emulator development. Real-device validation is still pending.
- [fm1-dock's previous boot-slot work](https://github.com/joakimeriksson/fm1-dock/pull/115). The earlier handoff is a reference for reset and recovery behavior. This project uses a separate manager and a multi-entry catalog. The board source and original license notices are in [platform/NOTICE.md](platform/NOTICE.md).
- [Kura v0.1.0 node API](https://github.com/shiftz300/kura/blob/v0.1.0/docs/node-api.md) and [object protocol](https://github.com/shiftz300/kura/blob/v0.1.0/docs/object-protocol.md).
