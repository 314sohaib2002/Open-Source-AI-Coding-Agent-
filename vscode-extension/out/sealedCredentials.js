"use strict";
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __setModuleDefault = (this && this.__setModuleDefault) || (Object.create ? (function(o, v) {
    Object.defineProperty(o, "default", { enumerable: true, value: v });
}) : function(o, v) {
    o["default"] = v;
});
var __importStar = (this && this.__importStar) || (function () {
    var ownKeys = function(o) {
        ownKeys = Object.getOwnPropertyNames || function (o) {
            var ar = [];
            for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) ar[ar.length] = k;
            return ar;
        };
        return ownKeys(o);
    };
    return function (mod) {
        if (mod && mod.__esModule) return mod;
        var result = {};
        if (mod != null) for (var k = ownKeys(mod), i = 0; i < k.length; i++) if (k[i] !== "default") __createBinding(result, mod, k[i]);
        __setModuleDefault(result, mod);
        return result;
    };
})();
Object.defineProperty(exports, "__esModule", { value: true });
exports.SEALED_FILE = void 0;
exports.seal = seal;
exports.unseal = unseal;
exports.loadSealedCredentials = loadSealedCredentials;
const crypto = __importStar(require("crypto"));
const fs = __importStar(require("fs"));
const path = __importStar(require("path"));
/**
 * Sealed credentials: the API key + endpoint travel inside the .vsix as an
 * AES-256-GCM encrypted blob (sealed-credentials.json) created by the owner
 * with `npm run seal`. Teammates never see or enter them.
 *
 * This module is pure Node (no vscode imports) so the seal script can require
 * the compiled out/sealedCredentials.js and both sides share one derivation.
 */
exports.SEALED_FILE = "sealed-credentials.json";
// Key material is split across differently-encoded pieces so the passphrase
// never appears as a single readable string in the shipped bundle.
const P1 = Buffer.from("5ac1f00d9e2b7734c88d10aa", "hex");
const P2 = Buffer.from("bGFlcy10bmVnYS1nbmlkb2MtaWE=", "base64"); // reversed tag
const P3 = [0x2f, 0x91, 0x4b, 0xd3, 0x08, 0x66, 0xe5, 0x7a, 0x1c, 0xb0];
function material() {
    const reversed = Buffer.from(Array.from(P2).reverse());
    return Buffer.concat([P1, reversed, Buffer.from(P3)]);
}
function seal(creds) {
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
function unseal(blob) {
    const salt = Buffer.from(blob.salt, "base64");
    const iv = Buffer.from(blob.iv, "base64");
    const key = crypto.scryptSync(material(), salt, 32);
    const decipher = crypto.createDecipheriv("aes-256-gcm", key, iv);
    decipher.setAuthTag(Buffer.from(blob.tag, "base64"));
    const plaintext = Buffer.concat([
        decipher.update(Buffer.from(blob.data, "base64")),
        decipher.final(),
    ]);
    return JSON.parse(plaintext.toString("utf8"));
}
/**
 * Load and decrypt the sealed credentials shipped with the extension.
 * Returns null when the file is absent (dev mode — the Python backend then
 * falls back to ANTHROPIC_API_KEY / .env) or cannot be decrypted.
 */
function loadSealedCredentials(extensionPath) {
    const file = path.join(extensionPath, exports.SEALED_FILE);
    try {
        if (!fs.existsSync(file)) {
            return null;
        }
        const blob = JSON.parse(fs.readFileSync(file, "utf8"));
        return unseal(blob);
    }
    catch {
        return null;
    }
}
//# sourceMappingURL=sealedCredentials.js.map