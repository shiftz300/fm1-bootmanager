// SPDX-License-Identifier: GPL-3.0-only
import {appFilesStatus, appRead, appTable, AppStatus, BOOT_AREA, bootTable,
  packageFlash, parsePackage, SECTOR} from "./upstream/formats.js";

const [filename, output, keyText] = process.argv.slice(2);
const key = Number(keyText);
const pack = parsePackage(await Bun.file(filename).bytes());
if (pack.model !== "FM-1") throw Error("Expected an FM-1 FWSC");
const flash = packageFlash(pack);
const banks = bootTable(flash).filter(entry => entry.name.startsWith("app_dir_head"));
const table = appTable(flash, key);
const prct = table.find(entry => entry.name === "PRCT" && entry.attr === 0x92 && entry.addr === 0);
if (banks.length !== 1 || banks[0].name !== "app_dir_head" || banks[0].addr !== BOOT_AREA ||
    (banks[0].len !== 0 && banks[0].len !== 0xffffffff) ||
    !prct || prct.len !== flash.length || prct.len % SECTOR || prct.len > 0xff000 ||
    appFilesStatus(flash,key) !== AppStatus.OK) {
  throw Error("Expected an intact single-bank application and its complete PRCT extent");
}
await Bun.write(output,appRead(flash,BOOT_AREA,0,prct.len-BOOT_AREA,key));
let tail = flash.length;
while (tail > BOOT_AREA && flash[tail - 1] === 255) --tail;
console.log(JSON.stringify({entries:table, erasedTail:tail - BOOT_AREA}));
