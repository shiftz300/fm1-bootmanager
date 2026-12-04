// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import {mkdir} from "node:fs/promises";
import {join} from "node:path";
import {nativePackage,nativeObject,nativeResidentSupported} from "../tools/native-install/installer.js";
import {appRead,appTable,crc16,enc,packageFlash,parsePackage,packageImage} from "../tools/native-install/upstream/formats.js";
const [site, destination] = process.argv.slice(2);
const rows = await Bun.file(join(site, "src/fm1-catalog.json")).json();
const gate = await Bun.file(join(site, "public/fm1/native-gate.bin")).bytes();
const app = await Bun.file(join(site, "public/fm1/native-installer.app1")).bytes();
const marker = new TextEncoder().encode("FM1-NATIVE-V1");
const pairAt = app.findIndex((_,at) => marker.every((v,i) => app[at+i] === v));
assert(pairAt > 0);
const v = new DataView(app.buffer, app.byteOffset);
v.setUint32(pairAt+184, 0x1980f,true);
app[pairAt+188] = 1;
v.setUint16(app.length-4,crc16(app.subarray(0,-8)),true);
await mkdir(destination,{recursive:true});
await Bun.write(join(destination,"stage"),app.subarray(0,-8));
const assets = join(site, "public/fm1");
const stock = rows.find(row => row.profile.id === "jangada");
const reference = packageFlash(parsePackage(await Bun.file(join(assets,stock.file)).bytes()));
const masks = [];

function wrapFirmware(target) {
  const raw=packageImage(target,target.length), fwsc=new Uint8Array(raw.length+20);
  const model=new TextEncoder().encode("FM-1_016");
  for(let i=0;i<20;i++){
    fwsc.set(raw.subarray(i*47,i*47+47),i*48);
    fwsc[i*48+47]=i<model.length?model[i]+i+1:0x7d;
  }
  fwsc.set(raw.subarray(940),960);
  return fwsc;
}

async function fixture(id, source, format, old = reference) {
  const resident = await nativeResidentSupported(source, format);
  await Bun.write(join(destination,id+".kni"),await nativeObject(source,format,0x980f,resident));
  if (!resident) return;
  const pack = await nativePackage(source,format,0x980f,{gate,app});
  const target = new Uint8Array(0x100000).fill(0xff);
  target.set(old.subarray(0,0x4000));
  target.set(pack.target.subarray(0x4000),0x4000);
  target.set(old.subarray(0x93000),0x93000);
  const residentNor = target.slice();
  // The write-path test uses distinct user bytes in the protected regions.
  for (const [lo, hi] of [[0x93000,0xe9000],[0xe9000,0xea000],[0xea000,0xfc000]]) {
    for (let i=lo;i<hi;i+=709) residentNor[i]=(i>>>8)&255;
  }
  const records=appTable(target,0x980f);
  assert.equal(records[0].addr,0x02081000);
  masks.push(target.slice(0x92f00,0x92f48));
  await Bun.write(join(destination,id+".nor"),residentNor);
  await Bun.write(join(destination,id+".fwsc"),wrapFirmware(target));
  console.log(id,pack.target.length.toString(16),"resident pack ready");
}

for (const row of rows.filter(row => row.profile.boot.method === "native-fwsc")) {
  const source = await Bun.file(join(assets,row.file)).bytes();
  await fixture(row.profile.id,source,"fwsc",packageFlash(parsePackage(source)));
}
const area = appRead(reference,0x4000,0,0x8e25b,0x980f).slice();
// This local .area is absent from the website list and has a different digest.
area[13] ^= 1;
new DataView(area.buffer).setUint16(0,crc16(area.subarray(2,32)),true);
assert(await nativeResidentSupported(area,"area"));
const unfamiliar = reference.slice();
unfamiliar.set(enc(area.subarray(0,32),0x980f),0x4000);
assert(await nativeResidentSupported(wrapFirmware(unfamiliar),"fwsc"));
await fixture("local-area",area,"area");
const ram = rows.find(row => row.profile.id === "scintilla");
const localRam = await Bun.file(join(assets,ram.file)).bytes();
assert(await nativeResidentSupported(localRam,"ram"));
await fixture("local-ram",localRam,"ram");

const wrongRegions = area.slice();
const directory = new DataView(wrongRegions.buffer);
// The application records remain individually CRC-valid. The VM moves
// into the program region, so a signed object must still be rejected.
const vm = appTable(reference,0x980f).findIndex(row => row.name === "VM") * 32;
assert(vm >= 64);
directory.setUint32(vm + 4,0x90000,true);
directory.setUint16(vm,crc16(wrongRegions.subarray(vm + 2,vm + 32)),true);
directory.setUint16(2,crc16(wrongRegions.subarray(32)),true);
directory.setUint16(0,crc16(wrongRegions.subarray(2,32)),true);
assert(!await nativeResidentSupported(wrongRegions,"area"));
await Bun.write(join(destination,"invalid-regions.kni"),await nativeObject(wrongRegions,"area"));

for (const mask of masks) assert.deepEqual(mask,masks[0]);
