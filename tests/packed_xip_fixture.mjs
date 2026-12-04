// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import {nativePackage} from "../tools/native-install/installer.js";
import {appTable,packageFlash,parsePackage,packageImage,FLASH_SIZE,BOOT_AREA} from
  "../tools/native-install/upstream/formats.js";

const [stock, areaFile, output, keyText] = process.argv.slice(2);
const known = packageFlash(parsePackage(await Bun.file(stock).bytes()));
const key = Number(keyText);
const image = await Bun.file(areaFile).bytes();
const plan = await nativePackage(image,"area",key);
const flash = new Uint8Array(FLASH_SIZE).fill(255);
flash.set(known);
flash.set(plan.target.subarray(BOOT_AREA),BOOT_AREA);
assert.deepEqual(flash.subarray(0,BOOT_AREA),known.subarray(0,BOOT_AREA));
const raw = packageImage(flash,flash.length), fwsc = new Uint8Array(raw.length + 20);
const id = new TextEncoder().encode("FM-1_016");
for (let i=0;i<20;i++) {
  fwsc.set(raw.subarray(i*47,i*47+47),i*48);
  fwsc[i*48+47] = i<id.length ? id[i]+i+1 : 0x7d;
}
fwsc.set(raw.subarray(940),960);
await Bun.write(output,fwsc);
console.log(appTable(plan.target,key)[0].addr.toString(16));
