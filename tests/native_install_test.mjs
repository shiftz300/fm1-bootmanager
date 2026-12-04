// SPDX-License-Identifier: GPL-3.0-only
// bun tests/native_install_test.mjs WEBSITE [native emulator executable]
import assert from "node:assert/strict";
import {mkdtemp,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join,resolve} from "node:path";
import {nativePackage,prepareNative,installNative} from "../tools/native-install/installer.js";
import {BOOT_AREA,FLASH_SIZE,crc32,packageFlash,parsePackage,packageImage,sha256Hex} from "../tools/native-install/upstream/formats.js";

const [website, simulator]=process.argv.slice(2);
const entries=await Bun.file(join(website,"src/fm1-catalog.json")).json();
const asset=file=>Bun.file(join(website,"public/fm1",file)).bytes();
const original=entries.find(e=>e.profile.id==="mvave-v15");
const flash=new Uint8Array(FLASH_SIZE).fill(0xff);
flash.set(packageFlash(parsePackage(await asset(original.file))));
const base=flash.slice(0,BOOT_AREA);
const board={info:{key:0x980f},unit:{
  readAll:async()=>flash.slice(),check:async()=>crc32(flash),
  async serveUpdate(packageBytes){
    const data=packageBytes.subarray(0x400);
    flash.set(data.subarray(BOOT_AREA), BOOT_AREA);
  }
}};
function emulatorPackage() {
  // The emulator accepts an FM-1 update container; it supplies the SPL handoff.
  const raw=packageImage(flash,flash.length), result=new Uint8Array(raw.length+20);
  const id=new TextEncoder().encode("FM-1_016");
  for(let i=0;i<20;i++){
    result.set(raw.subarray(i*47,i*47+47),i*48);
    result[i*48+47]=i<id.length?id[i]+i+1:0x7d;
  }
  result.set(raw.subarray(940),960);return result;
}
const dir=await mkdtemp(join(tmpdir(),"fm1-native-"));
try {
  for(const e of entries.filter(e=>e.profile.boot.method!=="hybrid-xip")){
    const method=e.profile.boot.method, sloop=method==="shared-nor";
    const source=await asset(sloop?"sloop3-3.4.4.area":e.file);
    const format=sloop?"area":method==="ram"?"ram":"fwsc";
    const expected=sloop?"8c6e4344ed76a22bca27de8ac4a51e4489d840eb33542c7a7a48f839232df828":e.sha256;
    const plan=await prepareNative(board,source,format,expected);
    assert.deepEqual(plan.backup,flash);
    await installNative(board,plan);
    assert.deepEqual(flash.subarray(0,BOOT_AREA),base);
    assert.deepEqual(flash.subarray(plan.pkg.end),plan.backup.subarray(plan.pkg.end));
    if(simulator){
      const path=join(dir,e.profile.id+".fwsc");
      await Bun.write(path,emulatorPackage());
      const child=Bun.spawn([resolve(simulator),"--check-fwsc",path],{stdout:"pipe",stderr:"inherit"});
      const result=await new Response(child.stdout).text();
      assert.equal(await child.exited,0,e.profile.id);
      console.log(e.profile.id,result.trim());
    }else console.log(e.profile.id,plan.pkg.end.toString(16));
    const broken=source.slice();broken[format==="fwsc"?0:format==="ram"?64:32]^=1;
    await assert.rejects(nativePackage(broken,format,0x980f));
  }
  const source=await asset(original.file);
  await assert.rejects(nativePackage(source,"fwsc",0x2519));
  await assert.rejects(prepareNative(board,source,"fwsc","00".repeat(32)));
  const stale=await prepareNative(board,source,"fwsc",await sha256Hex(source));
  flash[0xfff00]^=1;
  await assert.rejects(installNative(board,stale));
}finally{await rm(dir,{recursive:true,force:true});}
