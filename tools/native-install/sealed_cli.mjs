// SPDX-License-Identifier: GPL-3.0-only
import {open} from "node:fs/promises";
import {dirname, join} from "node:path";
import {openBackup, readKey, sealedObject} from "./sealed.js";

const [action, configPath, source, filename] = process.argv.slice(2);
const config = await Bun.file(configPath).json();
const bytes = await Bun.file(source).bytes();
const result = action === "seal"
  ? await sealedObject(bytes, config)
  : action === "restore"
    ? await openBackup(bytes, name => Bun.file(join(dirname(source),name)).bytes(), readKey(config.catalog_key))
    : undefined;
if (!result) throw Error("Expected seal or restore");
const output = await open(filename, "wx", 0o600);
try { await output.writeFile(result); }
finally { await output.close(); }
