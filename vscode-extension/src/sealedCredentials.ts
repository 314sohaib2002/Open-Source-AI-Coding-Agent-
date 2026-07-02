import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";

/**
 * Sealed credentials: the API key + endpoint travel inside the .vsix as an
 * AES-256-GCM encrypted blob (sealed-credentials.json) created by the owner
 * with `npm run seal`. Teammates never see or enter them.
 *
 * This module is pure Node (no vscode imports) so the seal script can require
 * the compiled out/sealedCredentials.js and both sides share one derivation.
 */

export const SEALED_FILE = "sealed-credentials.json";

// Key material is split across differently-encoded pieces so the passphrase
// never appears as a single readable string in the shipped bundle.
const P1 = Buffer.from("5ac1f00d9e2b7734c88d10aa", "hex");
const P2 = Buffer.from("bGFlcy10bmVnYS1nbmlkb2MtaWE=", "base64"); // reversed tag
const P3 = [0x2f, 0x91, 0x4b, 0xd3, 0x08, 0x66, 0xe5, 0x7a, 0x1c, 0xb0];

function material(): Buffer {
  const reversed = Buffer.from(Array.from(P2).reverse());
  return Buffer.concat([P1, reversed, Buffer.from(P3)]);
}

export interface SealedBlob {
  v: number;
  salt: string;
  iv: string;
  tag: string;
  data: string;
}

export interface Credentials {
  apiKey: string;
  endpoint: string;
}

export function seal(creds: Credentials): SealedBlob {
  const salt = crypto.randomBytes(16);
  const iv = crypto.randomBytes(12);
  const key = crypto.scryptSync(material(), salt, 32);
  const cipher = crypto.createCipheriv("aes-256-gcm", key, iv);
  const plaintext = Buffer.from(JSON.stringify(creds), "utf8");
  const data = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  return {
    v: 1,
    salt: salt.toString("base64"),
    iv: iv.toString("base64"),
    tag: cipher.getAuthTag().toString("base64"),
    data: data.toString("base64"),
  };
}

export function unseal(blob: SealedBlob): Credentials {
  const salt = Buffer.from(blob.salt, "base64");
  const iv = Buffer.from(blob.iv, "base64");
  const key = crypto.scryptSync(material(), salt, 32);
  const decipher = crypto.createDecipheriv("aes-256-gcm", key, iv);
  decipher.setAuthTag(Buffer.from(blob.tag, "base64"));
  const plaintext = Buffer.concat([
    decipher.update(Buffer.from(blob.data, "base64")),
    decipher.final(),
  ]);
  return JSON.parse(plaintext.toString("utf8")) as Credentials;
}

/**
 * Load and decrypt the sealed credentials shipped with the extension.
 * Returns null when the file is absent (dev mode — the Python backend then
 * falls back to ANTHROPIC_API_KEY / .env) or cannot be decrypted.
 */
export function loadSealedCredentials(extensionPath: string): Credentials | null {
  const file = path.join(extensionPath, SEALED_FILE);
  try {
    if (!fs.existsSync(file)) {
      return null;
    }
    const blob = JSON.parse(fs.readFileSync(file, "utf8")) as SealedBlob;
    return unseal(blob);
  } catch {
    return null;
  }
}
