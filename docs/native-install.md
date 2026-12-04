# Native firmware installation on FM-1

The resident first stage is m-bootloader. The firmware stays at its linked address in the original application area. Normal power-on starts the installed application directly, with Kura powered off. One native application occupies the instrument at a time. Kura can hold the rest of the library.

## Using the installer

1. Select a firmware in the website. To use the FM-1's own picker, write each desired firmware to the Kura SD card with the same pairing configuration. The website adds its cover and signed entry to the six-row `fm1-native` catalog.
2. On an FM-1 with m-bootloader, hold REC while powering on and choose MIDI MODE. Connect the FM-1 by USB and choose **连接 FM-1 并备份** in **安装到 FM-1 · 离线启动**. Save the verified 1 MiB backup to your computer.
3. Choose **确认替换琴内固件** to install the selected image over USB. With m-bootloader's APP1 capability, **在琴上打开 Kura 固件目录** instead loads the Wi-Fi installer into SRAM. The FM-1 reads the signed directory using its own connection to Kura. Rotate SELECT to choose a firmware, press SEL to review and press SEL again to replace the application. HOME cancels before installation.
4. After installation, normal power-on starts the local firmware. Repeat step 2 to reopen the picker when a native application occupies the instrument. The web page can also install a local FM-1 FWSC, JLFS .area or standalone KRB1 image over USB.

The original SLOOP 3.4.4 .area includes its native executable and samples. Factory and community FWSC packages use their native flash layout. Independent KRB1 images receive a JLFS wrapper that copies the verified RAM segment to its original load address at startup. A raw binary with unknown entry or an application that relies on a separate XIP overlay needs its layout identified first.

### Drumlab

On the paired SLOOP launcher the single **Drumlab** entry runs the 1.0.0-ram.2 port. The original FWSC remains available for native flash installation. The RAM port opens the playing surface directly and GLO opens the guide. Its project storage is disabled. The port installs its stack protection before clearing low SRAM. This covers the old launcher's guard at 0x01C0B100, which lies inside Drumlab's BSS. The updated launcher also waits for SEL to be released before handing off. Passing the press into Drumlab switches it to pattern-chain editing on a fast local launch.

## Persistence, recovery and verification

Only physical sectors in `[0x4000, declared application end)` are eligible for programming. The maximum end is `0xFF000`. The device keeps its first 16 KiB and final 4 KiB. Native applications define their own save partitions. A switch to a different layout can overwrite data in the new image's range. The full backup is local to the browser and can be restored with [M-Flasher](https://github.com/jvitkauskas/m-flasher).

The Kura installation object starts with a 64-byte KNI1 header. It records the board, physical start, payload size, NOR encryption key identifier and SHA-256 of the sector digest table. The signed catalog pins the header. Each table entry authenticates one 4096-byte sector exactly as it will appear in physical NOR. The standard library uses the FM-1 package key 0x980F. The installer compares it with the connected unit's reported key. USB packaging of .area and KRB1 uses the actual unit key.

The RAM installer verifies all sectors, compares the current chip with the saved backup, and invalidates the application directory. It fetches against the same Kura object generation, checks each sector, programs changed sectors and reads back the result. It writes the directory sector last. If interrupted after erasing, reenter m-bootloader MIDI MODE to recover. Stage launch uses the [m-bootloader RAM-app ABI](https://github.com/jvitkauskas/m-bootloader/blob/main/docs/SPEC.md) at 0x01C30000. The personalized stage contains pairing credentials and the SHA-256 of the exact backup.

## Reproduce

From the manager repository, with the website, Kura, FM1 Dock and emulator sources available:

```sh
bun tests/native_install_test.mjs ../fm1-bootmanager-website \
  'build/netboot/native/FM-1 Netboot.app/Contents/MacOS/fm1-netboot'
python3 tests/native_installer_test.py --website ../fm1-bootmanager-website \
  --kura ../kura --dock "$FM1_DOCK" --emu-source "$FM1_EMU_SOURCE"
```

The first command checks all bundled native outputs on cold application entry using the modeled SPL handoff. The second executes the compiled pi32v2 RAM installer against the local Kura object server and the modeled 1 MiB NOR. It checks byte-for-byte results, invalid backups, a corrupt transfer and interruption during programming. The Wi-Fi modem and the physical MIDI link require a hardware test.

To rebuild the website artifacts with the Jieli toolchain configured:

```sh
bun build tools/native-install/installer.js --target browser --format esm \
  --outfile=../fm1-bootmanager-website/public/fm1/native-installer.js
cd ../fm1-bootmanager-website
python3 scripts/build-sloop-template.py --native ../fm1-bootmanager "$FM1_DOCK" ../kura public/fm1/native-installer.app1
bun run test
```

The template builder reports the pairing offset. If a toolchain or source change alters the template, update its pinned SHA-256 and pairing offset in `src/sloop-hybrid.js` and rerun the browser tests. The bundled M-Flasher protocol and formats carry their MIT license in `tools/native-install/upstream/LICENSE`.

## Resident mode for native FWSC

X0X, Jangada, Drumlab and FRASIL have a verified common application layout and a free window in their read-only program area. For these exact releases and the supported FM-1 firmware key, opt into **保留 HOME + EDIT 无线入口** during the initial USB install. Save the verified full backup locally. Write the desired firmware entries to the Kura SD card to populate the signed `fm1-resident` catalog.

Power on normally to open the installed firmware. Hold HOME + EDIT during power-on and release the keys to open the wireless installer. The two LEDs flash during the selection window. The native installer checks the signed image and retains the resident gate. It only writes within the common program area `[0x4000,0x93000)`. The boot area, VM, BTIF, user resources and key sector retain the bytes from the device. The resident stage keeps the initial USB backup fingerprint as a provisioning check.

Use the initial backup and m-bootloader's recovery mode if power fails during installation. Resident mode has been tested with a simulated SPL, NOR and Kura datagram exchange. First installation to a physical FM-1 still needs hardware verification. FM-1 V15, V16, Clipper and SLOOP use separate layouts.

Build the gate using `python3 tools/native_gate.py /path/to/website/public/fm1/native-gate.bin`. If it changes, update its digest in `tools/native-install/installer.js` before rebuilding the browser installer. Verify the resident images and switch cycle with:

```sh
python3 tests/resident_install_test.py --website ../fm1-bootmanager-website \
  --kura ../kura --dock "$FM1_DOCK" --emu-source "$FM1_EMU_SOURCE"
```
