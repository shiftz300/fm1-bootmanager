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

## Resident mode for compatible images

Opt into **保留 HOME + EDIT 无线入口** during the initial USB installation and save the full backup. To add a firmware to Kura, choose a release or import a local FWSC, JLFS .area or KRB1, then write it to the Kura SD card. The installer uses the same signed format for catalog entries and local files. Local imports derive the entry name from the filename.

Both the packer and the FM-1 check the layout. A native XIP image must use the primary application at `0x4000`, declare the common FM-1 storage map, and leave the resident program window empty. For standalone KRB1, the packer creates that layout automatically while preserving its SRAM load address. The layout checks use JLFS directory records, application bounds and the actual bytes of the resident window. See the [m-bootloader application directory and data-region specification](https://github.com/jvitkauskas/m-bootloader/blob/main/docs/SPEC.md#54-application-directory-and-bank-selection).

Power on normally to open the installed firmware. Hold HOME + EDIT during power-on and release the keys to open the wireless installer. The native installer checks the signed image and retains the resident gate. It writes within `[0x4000,0x93000)`. The boot area, VM, BTIF, user resources and key sector stay outside the write range. The initial USB backup fingerprint is retained for provisioning. An FM-1 already provisioned with the earlier resident stage needs the new stage installed once before it can switch to newly imported images.

FM-1 V15, V16, Clipper and the original SLOOP .area require their separate layouts. These images can use the compact wireless-entry builds and the sealed catalog below. The resident check rejects a different storage layout or an occupied gate window before erasing. Use the initial backup and m-bootloader recovery if power fails during installation. Radio association on a physical FM-1 requires a hardware test.

Build the gate using `python3 tools/native_gate.py /path/to/website/public/fm1/native-gate.bin`. If it changes, update its digest in `tools/native-install/installer.js` before rebuilding the browser installer. Verify the resident images and switch cycle with:

```sh
python3 tests/resident_install_test.py --website ../fm1-bootmanager-website \
  --kura ../kura --dock "$FM1_DOCK" --emu-source "$FM1_EMU_SOURCE"
```

## Compact companion for native XIP

The XIP packer checks the existing JLFS directory and the declared program boundary. It places the entry and compressed Wi-Fi stage in the erased suffix of `app.bin` and, if needed, the raw-erased tail after the last application file. The firmware still uses the original native entry on a normal cold boot. HOME + EDIT selects the Wi-Fi stage. If the stream's integrity check fails, the gate returns to the original entry.

```sh
python3 tools/compact_xip.py clipper.fwsc --inspect
python3 tools/compact_xip.py clipper.fwsc clipper-paired.area \
  --dock "$FM1_DOCK" --kura ../kura --config ./device.json \
  --installer ../fm1-bootmanager-website/public/fm1/native-installer.app1
```

Use the same development tools and device JSON as [packed SLOOP](packed-sloop.md). The paired .area contains credentials and is for local installation onto the associated FM-1. Publish the original, neutral APP1 to Kura under the printed object name. This command uses the legacy native installer. Use the sealed catalog below to switch between different flash layouts and retain the entry.

The Clipper reference image has 19,432 erased bytes in its program suffix and 2,752 bytes in the erased tail. A packed entry occupies about 21.9 KB across those two extents. The inspected original V15 and V16 images have only 544 and 0 erased bytes in the corresponding eligible extents. The same packer discovers and compresses their terminal SDK startup-copy blocks (41,052 and 86,088 bytes). It verifies the startup instructions and boot descriptor references, then redirects the copy instruction to the restored SRAM buffer. V16's DX7 resource stays byte-identical. The packed SLOOP path recompresses its RAM segment separately and keeps the factory sample bank in place.

Reproduce cold boot, key input, corrupted-stream fallback and byte-for-byte range checks against the original FWSC files with:

```sh
python3 tests/packed_xip_test.py clipper.fwsc fm1-v15.fwsc fm1-v16.fwsc --emu-source "$FM1_EMU_SOURCE" \
  --dock "$FM1_DOCK" --kura ../kura \
  --installer ../fm1-bootmanager-website/public/fm1/native-installer.app1
```

## Switching between different native layouts

The sealed catalog lets a provisioned FM-1 switch between original V15, V16, Clipper, SLOOP 3.4.4, XOX, Jangada, FRASIL and Drumlab layouts. Normal power-on starts the installed application from NOR without Wi-Fi. Hold HOME + EDIT at power-on to reopen the Kura firmware picker. Every installed image carries its own compact entry, with the original application address, storage map and SLOOP sample bank in place. For a local FWSC the packer checks the space and startup-copy layout automatically.

### Build and publish

Use the pairing JSON and toolchain from [packed SLOOP](packed-sloop.md). From the manager repository, build a neutral installer and prepare a library from original files.

```sh
python3 ../fm1-bootmanager-website/scripts/build-sloop-template.py --native --sealed \
  . "$FM1_DOCK" ../kura ./sealed-installer.app1
python3 tools/pack_sealed.py ./device.json ./kura-objects \
  --dock "$FM1_DOCK" --kura ../kura --installer ./sealed-installer.app1 \
  --initial ./v15-paired.area --cover 'SLOOP 3.4.4=./sloop-cover.png' \
  'FM-1 V15=./fm1-v15.fwsc' 'FM-1 V16=./fm1-v16.fwsc' \
  'SLOOP 3.4.4=./sloop3-3.4.4.area' 'Clipper=./clipper.fwsc'
```

The optional `--initial` exports the first firmware as a paired .area for a one-time USB install with m-bootloader. Save the current NOR with M-Flasher before provisioning. Keep both the pairing JSON and the exported .area private. Use the same pairing JSON when rebuilding the library. With Pillow installed, pass a `--cover` option for each firmware that has artwork.

Set `KURA_OBJECT_KEY` as described in the [Kura UDP client documentation](https://github.com/shiftz300/kura/blob/main/docs/udp-client.md) and set `KURA_HOST` to the node address, including port. Publish the generated objects under their filenames. Publish the catalog after the installer, images and any covers have been uploaded.

```sh
for file in ./kura-objects/*; do
  key=${file##*/}
  if [ "$key" != fm1-sealed ]; then
    kura-object "$KURA_HOST" put "$key" "$file" || exit 1
  fi
done
kura-object "$KURA_HOST" put fm1-sealed ./kura-objects/fm1-sealed
```

This build and publication flow uses the CLI. The existing browser installer continues to use its native and resident catalogs.

### Recovering radio calibration

Some firmware layouts leave no readable RF calibration in the active flash VM. Use a verified earlier 1 MiB backup of the **same FM-1** to generate a private pairing configuration with a validated copy of its RF records.

```sh
python3 tools/netboot.py recover-radio ./device.json ./earlier-nor.bin ./device-rf.json
python3 ../fm1-bootmanager-website/scripts/build-sloop-template.py --native --sealed \
  --radio-config ./device-rf.json . "$FM1_DOCK" ../kura ./sealed-installer.app1
```

Use `device-rf.json` with `pack_sealed.py`. The compact entry and fetched installer prefer valid calibration from the device's NOR and use the copy if the live VM lacks it. Each new firmware carries the copy inside its application image.

### Backups and recovery

Before any erase, the installer checks the entire target and its pairing. It writes the original 1 MiB NOR to Kura in sixteen encrypted 64 KiB objects and commits a signed manifest. The first 16 KiB and the final 4 KiB remain intact during installation. Different layouts can place code over the outgoing firmware's project or save area. The backup lets you restore the outgoing firmware and its data together.

In Kura's file tree, look for a manifest `k_fm1b-<24 hex digits>.a` or `.b` in `/KURA/objects`. Use the identifier without `k_` or the storage suffix to download it and its components. Export on the computer running Bun using the same pairing JSON.

```sh
backup=fm1b-REPLACE_WITH_THE_24_HEX_DIGITS
mkdir ./snapshot
kura-object "$KURA_HOST" get "$backup" "./snapshot/$backup" || exit 1
for part in 0 1 2 3 4 5 6 7 8 9 a b c d e f; do
  kura-object "$KURA_HOST" get "$backup-$part" "./snapshot/$backup-$part" || exit 1
done
bun tools/native-install/sealed_cli.mjs restore ./device.json "./snapshot/$backup" ./restored-nor.bin
```

Restore the resulting raw 1 MiB dump with M-Flasher in MIDI MODE. If a switch is interrupted after erase, the directory-last write sequence lets m-bootloader reach recovery. A failed backup stops the switch before erase.

The sealed image format uses AES-CTR with a per-image nonce. The signed catalog pins the header and its ciphertext sector hash table. The backup uses independent encryption and authentication keys derived from the same catalog key. Its manifest authenticates every component before the recovery command writes the local dump. [NIST SP 800-38A](https://csrc.nist.gov/pubs/sp/800/38/a/final)

Run the complete switch and recovery test with the production Kura object client and FM-1 emulator source.

```sh
python3 tests/sealed_install_test.py --website ../fm1-bootmanager-website \
  --dock "$FM1_DOCK" --kura ../kura --emu-source "$FM1_EMU_SOURCE" \
  --installer ./sealed-installer.app1 --client ../kura/target/release/kura-object
```
