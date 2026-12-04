// SPDX-License-Identifier: GPL-3.0-only
import {nativePackage} from "./installer.js";
import {BOOT_AREA, FLASH_SIZE, SECTOR} from "./upstream/formats.js";

export const imageHeaderBytes = 80;
export const backupManifestBytes = 572;
const backupChunk = 0x10000;
const imageLabel = "FM1 native image encryption v1";
const backupLabel = "FM1 NOR backup encryption v1";
const backupTagLabel = "FM1 NOR backup authentication v1";
const marker = new TextEncoder().encode("FM1-NATIVE-V1\0\0\0");
const text = new TextEncoder();
const decode = new TextDecoder();
const view = bytes => new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
const hash = async bytes => new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
const equal = (left, right) => left.length === right.length && left.every((v, i) => v === right[i]);
const toHex = bytes => Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");

export function readKey(hex) {
  if (typeof hex !== "string" || !/^[0-9a-f]{64}$/i.test(hex))
    throw Error("Expected a 32-byte key in hexadecimal");
  return Uint8Array.from(hex.match(/../g), octet => parseInt(octet, 16));
}

async function hmac(key, bytes) {
  const handle = await crypto.subtle.importKey("raw", key, {name:"HMAC", hash:"SHA-256"}, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", handle, bytes));
}

async function aesKey(root, label) {
  const derived = await hmac(root, text.encode(label));
  return crypto.subtle.importKey("raw", derived.subarray(0, 16), "AES-CTR", false, ["encrypt", "decrypt"]);
}

async function crypt(action, key, nonce, start, bytes) {
  const counter = new Uint8Array(16);
  counter.set(nonce);
  view(counter).setUint32(12, start / 16, false);
  return new Uint8Array(await crypto.subtle[action]({name:"AES-CTR", counter, length:32}, key, bytes));
}

function pairingOffset(area, config, catalogKey) {
  const objectKey = readKey(config.object_key);
  let found = -1;
  for (let i = 0x120; i <= area.length - 220; ++i) {
    if (!marker.every((byte, j) => byte === area[i + j])) continue;
    if (found !== -1) throw Error("The area contains multiple pairing records");
    found = i;
  }
  if (found < 0 || view(area).getUint32(found + 184, true) !== config.device_key ||
      !equal(area.subarray(found + 120, found + 152), objectKey) ||
      !equal(area.subarray(found + 152, found + 184), catalogKey))
    throw Error("The area was not packed with this FM-1 pairing");
  return found;
}

export async function sealedObject(area, config) {
  const catalogKey = readKey(config.catalog_key);
  const pairAt = pairingOffset(area, config, catalogKey);
  const plan = await nativePackage(area, "area", config.device_key);
  const payload = plan.target.subarray(BOOT_AREA);
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const key = await aesKey(catalogKey, imageLabel);
  const ciphertext = await crypt("encrypt", key, nonce, 0, payload);
  const table = new Uint8Array(ciphertext.length / SECTOR * 32);
  for (let offset = 0; offset < ciphertext.length; offset += SECTOR)
    table.set(await hash(ciphertext.subarray(offset, offset + SECTOR)), offset / SECTOR * 32);
  const header = new Uint8Array(imageHeaderBytes);
  header.set(text.encode("KNI2"));
  [1, BOOT_AREA, payload.length, config.device_key].forEach((value, i) =>
    view(header).setUint32(4 + i * 4, value, true));
  header.set(await hash(table), 24);
  header.set(nonce, 64);
  view(header).setUint32(76, pairAt, true);

  const image = new Uint8Array(header.length + table.length + payload.length);
  image.set(header);
  image.set(table, header.length);
  image.set(ciphertext, header.length + table.length);
  return image;
}

export async function openBackup(manifest, readPart, catalogKey) {
  if (manifest.length !== backupManifestBytes || decode.decode(manifest.subarray(0,4)) !== "KNB1" ||
      view(manifest).getUint32(16,true) !== FLASH_SIZE || view(manifest).getUint32(20,true) !== backupChunk)
    throw Error("Invalid FM-1 NOR backup manifest");
  const macKey = await hmac(catalogKey, text.encode(backupTagLabel));
  if (!equal(await hmac(macKey, manifest.subarray(0, -32)), manifest.subarray(-32)))
    throw Error("NOR backup authentication failed");
  const nonce = manifest.subarray(4, 16);
  const name = "fm1b-" + toHex(nonce);
  const key = await aesKey(catalogKey, backupLabel);
  const output = new Uint8Array(FLASH_SIZE);
  for (let part = 0; part < FLASH_SIZE / backupChunk; ++part) {
    const bytes = await readPart(name + "-" + part.toString(16));
    const digest = 28 + part * 32;
    if (bytes.length !== backupChunk || !equal(await hash(bytes), manifest.subarray(digest, digest + 32)))
      throw Error("Missing or damaged NOR backup part " + part);
    const offset = part * backupChunk;
    output.set(await crypt("decrypt", key, nonce, offset, bytes), offset);
  }
  return output;
}
