// SPDX-License-Identifier: GPL-3.0-only
import assert from "node:assert/strict";
import {mkdir} from "node:fs/promises";
import {join} from "node:path";
import {nativePackage,nativeObject,nativeResidentSupported} from "../tools/native-install/installer.js";
import {appTable,crc16,packageFlash,parsePackage,sha256Hex,packageImage} from "../tools/native-install/upstream/formats.js";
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
let masks=[];
for (const e of rows.filter(e=>e.profile.boot.method === "native-fwsc")){
  const id=e.profile.id;
  const src = await Bun.file(join(site,"public/fm1",e.file)).bytes();
  await Bun.write(join(destination,id+".kni"),await nativeObject(src,"fwsc"));
  if(!nativeResidentSupported(await sha256Hex(src))) continue;
  const old = packageFlash(parsePackage(src));
  const pack = await nativePackage(src,"fwsc",0x980f,{gate,app});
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
  const raw=packageImage(target,target.length), fwsc=new Uint8Array(raw.length+20);
  const model=new TextEncoder().encode("FM-1_016");
  for(let i=0;i<20;i++){
    fwsc.set(raw.subarray(i*47,i*47+47),i*48);
    fwsc[i*48+47]=i<model.length?model[i]+i+1:0x7d;
  }
  fwsc.set(raw.subarray(940),960);
  await Bun.write(join(destination,id+".fwsc"),fwsc);
  console.log(id,pack.target.length.toString(16),"resident pack ready");
}
for(const mask of masks) assert.deepEqual(mask,masks[0]);
