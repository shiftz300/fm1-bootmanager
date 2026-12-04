// SPDX-License-Identifier: GPL-3.0-only
import {nativePackage} from "../tools/native-install/installer.js";
import {appTable, BOOT_AREA, FLASH_SIZE, SECTOR, packageFlash, packageImage, parsePackage} from "../tools/native-install/upstream/formats.js";

const [operation, input, output, seed] = process.argv.slice(2);
const key = 0x980f;
const bytes = await Bun.file(input).bytes();
if (operation === "seed") {
  const known = packageFlash(parsePackage(bytes));
  const flash = Uint8Array.from({length: FLASH_SIZE}, (_, i) => i & 255);
  flash.set(known.subarray(0, BOOT_AREA));
  const keySector = FLASH_SIZE - SECTOR;
  flash.set(known.subarray(keySector), keySector);
  await Bun.write(output, flash);
} else if (operation === "install") {
  const flash = await Bun.file(seed).bytes();
  const plan = await nativePackage(bytes,"area",key);
  flash.set(plan.target.subarray(BOOT_AREA),BOOT_AREA);
  await Bun.write(output,flash);
} else if (operation === "wrap") {
  const image = packageImage(bytes,bytes.length);
  const wrapped = new Uint8Array(image.length + 20);
  const model = new TextEncoder().encode("FM-1_016");
  for (let i=0;i<20;i++) {
    wrapped.set(image.subarray(i*47,i*47+47),i*48);
    wrapped[i*48+47]=i<model.length ? model[i]+i+1 : 0x7d;
  }
  wrapped.set(image.subarray(940),960);
  await Bun.write(output,wrapped);
  console.log(appTable(bytes,key)[0].addr.toString(16));
} else {
  throw Error("Expected seed, install or wrap");
}
