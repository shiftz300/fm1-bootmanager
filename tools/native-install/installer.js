// SPDX-License-Identifier: GPL-3.0-only
// Native application layout for the 1 MiB FM-1 with m-bootloader in MIDI MODE.
import {appRead, appTable, appFilesStatus, AppStatus, BOOT_AREA, FLASH_SIZE, SECTOR, crc16, crc32,
  bootTable, enc, packageFlash, packageImage, parsePackage, sha256Hex} from "./upstream/formats.js";
import {findPorts, FINISH, Link, Unit} from "./upstream/protocol.js";

const KEY_SECTOR = FLASH_SIZE - SECTOR;
const prefix = [4, 129, 128, 0];
const text = new TextEncoder();
const view = b => new DataView(b.buffer, b.byteOffset, b.byteLength);
// firmware/native_ram_entry.S, linked at 0x02000120.
const trampoline = Uint8Array.from("048180006000c1ff400100021205130524161505a505fb3ff35c2000d4000000"
  .match(/../g), x => parseInt(x, 16));

async function ramArea(image) {
  if (image.length < 96 || !prefix.every((v,i) => image[64+i] === v)) throw Error("RAM 固件入口无效。");
  const h = view(image), at = h.getUint32(8,true), size = image.length - 64;
  if (new TextDecoder().decode(image.subarray(0,4)) !== "KRB1" || h.getUint32(4,true) !== 1 ||
      at < 0x1c0f000 || h.getUint32(12,true) !== at || at + size > 0x1c7fd50 || (at | size) % 4 ||
      h.getUint32(16,true) !== size || h.getUint32(20,true) !== 1 || h.getBigUint64(56,true) !== 0n)
    throw Error("固件不符合 FM-1 独立 RAM 镜像格式。");
  const sha = await crypto.subtle.digest("SHA-256", image.subarray(64));
  if (!new Uint8Array(sha).every((v,i) => v === image[24+i])) throw Error("RAM 固件摘要不符。");
  const area = new Uint8Array(0x120 + trampoline.length + 8 + size).fill(255);
  const v = view(area), descriptor = 0x120 + trampoline.length;
  area.set(trampoline, 0x120);
  v.setUint32(descriptor, at, true);
  v.setUint32(descriptor+4, size / 4, true);
  area.set(image.subarray(64), descriptor+8);
  const checksum = crc16(area.subarray(0x120));
  function record(start, addr, length, attr, index, name) {
    area.fill(0, start, start+32);
    v.setUint16(start+2, checksum, true);
    v.setUint32(start+4, addr, true);
    v.setUint32(start+8, length, true);
    area[start+12] = attr;
    v.setUint16(start+14, index, true);
    area.set(text.encode(name), start+16);
    v.setUint16(start, crc16(area.subarray(start+2,start+32)), true);
  }
  record(0, 0x02000120, area.length, 0x83, 0, "app_area_head");
  record(32, 0x120, area.length-0x120, 0x82, 1, "app.bin");
  return area;
}

// A layout contract for the resident window. It applies to any image
// whose JLFS directory and unused bytes satisfy the contract.
const gateAt = 0x85000, gateEnd = 0x92000, recordAt = 0x92f00;
const residentEnd = 0x93000, residentRootSize = 0x8e25b;
const residentAppAt = 0x120, residentAppSize = 0x8dfbc;
const residentRegions = [
  ["VM", 0x93000, 0x56000, 0x12],
  ["PRCT", 0, 0x93000, 0x92],
  ["BTIF", 0xe9000, 0x1000, 0x92],
  ["USR", 0xea000, 0x12000, 0x92],
];

function residentLayout(target, key) {
  if (target.length !== residentEnd) throw Error("应用区大小不符合常驻布局。");
  const [root, file, ...others] = appTable(target, key);
  if (root?.name !== "app_area_head" || root.attr !== 0x83 ||
      root.addr !== 0x02000120 || root.len !== residentRootSize ||
      file?.name !== "app.bin" || file.attr !== 0x82 ||
      file.addr !== residentAppAt || file.len !== residentAppSize)
    throw Error("应用入口或 JLFS 文件布局不符合常驻布局。");
  const regions = others.filter(entry => entry.attr !== 0x82);
  if (regions.length !== residentRegions.length || !residentRegions.every(
    ([name, addr, len, attr]) => regions.some(entry =>
      entry.name === name && entry.addr === addr && entry.len === len && entry.attr === attr)))
    throw Error("固件的存档或校准区布局不同。");
  if (others.some(entry => entry.attr === 0x82 && (
    entry.addr < file.addr + file.len || entry.addr + entry.len > root.len)))
    throw Error("应用文件与程序区重叠或越界。");
  const plain = appRead(target, BOOT_AREA, 0, root.len, key);
  if (crc16(plain.subarray(32)) !== root.dataCrc)
    throw Error("JLFS 应用区校验失败。");
  if (!plain.subarray(gateAt - BOOT_AREA, gateEnd - BOOT_AREA).every(byte => byte === 255) ||
      !target.subarray(recordAt, recordAt + 72).every(byte => byte === 255))
    throw Error("固件占用了常驻区域。");
  return {root, file, plain};
}

function residentRamArea(area) {
  if (area.length > gateAt - BOOT_AREA) throw Error("RAM 固件包装后超出常驻程序区。");
  const padded = new Uint8Array(residentEnd - BOOT_AREA).fill(255);
  padded.set(area);
  const data = view(padded);
  data.setUint32(8, residentRootSize, true);
  data.setUint32(40, residentAppSize, true);
  data.setUint16(34, crc16(padded.subarray(residentAppAt, residentAppAt + residentAppSize)), true);
  data.setUint16(32, crc16(padded.subarray(34, 64)), true);
  for (const [index, [name, addr, len, attr]] of residentRegions.entries()) {
    const at = 64 + index * 32;
    padded.fill(0, at, at + 32);
    data.setUint32(at + 4, addr, true);
    data.setUint32(at + 8, len, true);
    padded[at + 12] = attr;
    padded.set(text.encode(name), at + 16);
    data.setUint16(at, crc16(padded.subarray(at + 2, at + 32)), true);
  }
  data.setUint16(2, crc16(padded.subarray(32, residentRootSize)), true);
  data.setUint16(0, crc16(padded.subarray(2, 32)), true);
  return padded.subarray(0, residentRootSize);
}

async function embedResident(target, key, resident) {
  const {gate, app} = resident;
  if (await sha256Hex(gate) !== "20136e1241c7eb37642c3db92353f1590658af2ce0d88587a2e5521d706375f3" ||
      key !== 0x980f || target.length !== 0x93000 || app.length < 8 ||
      new TextDecoder().decode(app.slice(-8,-4)) !== "APP1" ||
      view(app).getUint16(app.length-4,true) !== crc16(app.subarray(0,-8)))
    throw Error("常驻启动器校验失败。");
  const {root, file, plain} = residentLayout(target, key);
  const offset = gateAt - BOOT_AREA, descriptor = offset + gate.length;
  const stage = descriptor + 12, payload = app.subarray(0, -8);
  if (stage + payload.length > gateEnd - BOOT_AREA)
    throw Error("常驻启动器超出保留区。");
  const old = plain.slice(0,64), v = view(plain);
  plain.set(gate,offset);
  v.setUint32(descriptor,root.addr,true);
  v.setUint32(descriptor+4,stage-offset,true);
  v.setUint32(descriptor+8,payload.length,true);
  plain.set(payload,stage);
  v.setUint32(4, 0x02000000+offset,true);
  v.setUint16(34,crc16(plain.subarray(file.addr,file.addr+file.len)),true);
  v.setUint16(32,crc16(plain.subarray(34,64)),true);
  v.setUint16(2,crc16(plain.subarray(32)),true);
  v.setUint16(0,crc16(plain.subarray(2,32)),true);
  for (const [first,end] of [[0,64],[offset,gateEnd-BOOT_AREA]]) {
    for (let at=first; at<end; at+=32)
      target.set(enc(plain.subarray(at,at+32),key ^ (at>>>2)), BOOT_AREA+at);
  }
  // Equal-length JLFS files use the same CRC16 delta for this fixed overlay.
  // ENC is XOR, so the same 64-byte mask applies to the physical header.
  target.set(text.encode("NGR1"),recordAt);
  target.set(old.map((b,i)=>b ^ plain[i]),recordAt+4);
  view(target).setUint32(recordAt+68,crc32(target.subarray(recordAt,recordAt+68)),true);
  if (appFilesStatus(target,key) !== AppStatus.OK) throw Error("常驻镜像回读校验失败。");
}

async function nativeTarget(image, format, key, residentLayoutRequired = false) {
  if (!(image instanceof Uint8Array) || !Number.isInteger(key) || key < 0 || key > 65535)
    throw Error("无效的镜像或设备参数。");
  let target;
  if (format === "fwsc") {
    const pkg = parsePackage(image);
    if (pkg.model !== "FM-1") throw Error("此固件包的机型不是 FM-1。");
    target = packageFlash(pkg).slice();
    if (residentLayoutRequired) {
      const banks = bootTable(target).filter(entry => entry.name.startsWith("app_dir_head"));
      if (banks.length !== 1 || banks[0].name !== "app_dir_head" || banks[0].addr !== BOOT_AREA ||
          (banks[0].len !== 0 && banks[0].len !== 0xffffffff))
        throw Error("仅支持应用区位于 0x4000 的单区 FWSC。");
    }
  } else if (format === "ram" || format === "area") {
    let area = format === "ram" ? await ramArea(image) : image;
    if (residentLayoutRequired && format === "ram") area = residentRamArea(area);
    if (area.length < 64 || area.length > KEY_SECTOR - BOOT_AREA) throw Error("应用区大小超出范围。");
    target = new Uint8Array(BOOT_AREA + Math.ceil(area.length/SECTOR)*SECTOR).fill(255);
    for (let i=0; i<area.length; i+=32) target.set(enc(area.subarray(i,i+32),key ^ (i >>> 2)), BOOT_AREA+i);
  } else throw Error("未知的原生安装格式。");
  if (target.length > KEY_SECTOR || target.length <= BOOT_AREA || target.length % SECTOR)
    throw Error("镜像越过 FM-1 应用区。");
  const table = appTable(target, key);
  if (table[0]?.name !== "app_area_head" || table[0].attr !== 0x83 ||
      !table.some(e => e.name === "app.bin" && e.attr === 0x82) || appFilesStatus(target,key) !== AppStatus.OK)
    throw Error("应用文件目录、CRC 或设备密钥不匹配。");
  if (residentLayoutRequired) residentLayout(target, key);
  return target;
}

export async function nativeResidentSupported(image, format, key = 0x980f) {
  try {
    await nativeTarget(image, format, key, true);
    return true;
  } catch {
    return false;
  }
}

export async function nativePackage(image, format, key, resident) {
  const target = await nativeTarget(image, format, key, Boolean(resident));
  if (resident) await embedResident(target, key, resident);
  target.fill(255, 0, BOOT_AREA); // m-bootloader retains the unit's own boot area.
  return {image:packageImage(target,target.length), end:target.length, target};
}

// The signed directory pins this header. The header pins a list of sector
// digests so a RAM installer can validate every fetch before programming NOR.
export async function nativeObject(source, format, key = 0x980f, resident = false) {
  const target = await nativeTarget(source, format, key, resident);
  const payload = target.subarray(BOOT_AREA);
  const hashes = new Uint8Array(payload.length / SECTOR * 32);
  for (let pos = 0; pos < payload.length; pos += SECTOR) {
    hashes.set(new Uint8Array(await crypto.subtle.digest("SHA-256",payload.subarray(pos,pos+SECTOR))), pos / SECTOR * 32);
  }
  const header = new Uint8Array(64), v = view(header);
  header.set(text.encode("KNI1"));
  [1,BOOT_AREA,payload.length,key].forEach((n,i) => v.setUint32(4+i*4,n,true));
  header.set(new Uint8Array(await crypto.subtle.digest("SHA-256",hashes)),24);
  const object = new Uint8Array(header.length+hashes.length+payload.length);
  object.set(header); object.set(hashes,64); object.set(payload,64+hashes.length);
  return object;
}

export async function connectFm1() {
  if (!navigator.requestMIDIAccess) throw Error("此浏览器不支持 Web MIDI，请在桌面 Chrome 或 Edge 打开。");
  const access = await navigator.requestMIDIAccess({sysex:true});
  const ports = findPorts(access).filter(p => /fm-?1.*update/i.test(p.output.name));
  if (ports.length !== 1) throw Error("请只连接一台 FM-1，按住 REC 开机，在引导菜单中选择 MIDI MODE。");
  const link = new Link(ports[0].input,ports[0].output), unit = new Unit(link);
  try {
    const identity = await unit.identity();
    if (identity !== "ota-FM-1_900") throw Error("FM-1 尚未进入 m-bootloader 的 MIDI MODE。");
    const info = await unit.info();
    if (info?.kind !== "bootloader" || info.protocol !== 1 || info.capacity !== FLASH_SIZE)
      throw Error("需要支持 MIDI MODE 的 FM-1 m-bootloader 和 1 MiB NOR。");
    return {unit,info,close:() => link.close()};
  } catch (error) { link.close(); throw error; }
}

export async function prepareNative(session, source, format, sha, onRead, resident) {
  if (await sha256Hex(source) !== sha) throw Error("固件下载校验失败。");
  let pkg = resident ? undefined : await nativePackage(source,format,session.info.key);
  const backup = await session.unit.readAll(FLASH_SIZE,onRead);
  if (await session.unit.check(0,FLASH_SIZE) !== crc32(backup)) throw Error("备份与琴内数据不一致。");
  if (resident) {
    const app = await resident.personalize(backup);
    pkg = await nativePackage(source,format,session.info.key,{gate:resident.gate,app});
  }
  return {backup, pkg, checksum:crc32(backup)};
}

export async function installNative(session, prepared, onProgress) {
  if (await session.unit.check(0,FLASH_SIZE) !== prepared.checksum)
    throw Error("琴内数据已变化，请重新读取。");
  await session.unit.serveUpdate(prepared.pkg.image, {finish:FINISH.LOADER, onProgress});
}
