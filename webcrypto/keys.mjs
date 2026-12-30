import { getKeys, PrivateExport } from "micro-key-producer/ssh.js";
import { ml_kem768_x25519 as xwing } from "@noble/post-quantum/hybrid.js";

const text = (s) => new TextEncoder().encode(s);
const random = (n) => crypto.getRandomValues(new Uint8Array(n));
const format = "TGVault-SSH-1";
const registry = text("TGVault/v1/X-Wing from dedicated OpenSSH Ed25519 seed");
const base64 = (bytes) => btoa(String.fromCharCode(...bytes));
const bytes = (str) => Uint8Array.from(atob(str), (c) => c.charCodeAt(0));

async function backupKey(pass, salt) {
  const pw = await crypto.subtle.importKey("raw", text(pass), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey(
    { name: "PBKDF2", hash: "SHA-256", salt, iterations: 1000000 },
    pw,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

export async function generate(pass) {
  if (pass.length < 14) throw Error("Usa una frase de al menos 14 caracteres.");
  const secret = random(32),
    iv = random(12),
    salt = random(16);
  const ssh = text(getKeys(secret, "TGVault").privateKey);
  secret.fill(0);
  try {
    const key = await backupKey(pass, salt);
    const encrypted = await crypto.subtle.encrypt(
      { name: "AES-GCM", iv, additionalData: text(format) },
      key,
      ssh,
    );
    return JSON.stringify({
      format,
      salt: base64(salt),
      iv: base64(iv),
      data: base64(new Uint8Array(encrypted)),
    });
  } finally {
    ssh.fill(0);
  }
}

export async function unlock(source, pass) {
  let value = source.trim();
  if (value.startsWith("{")) {
    const data = JSON.parse(value);
    if (data.format !== format) throw Error();
    const key = await backupKey(pass, bytes(data.salt));
    const raw = new Uint8Array(
      await crypto.subtle.decrypt(
        { name: "AES-GCM", iv: bytes(data.iv), additionalData: text(format) },
        key,
        bytes(data.data),
      ),
    );
    value = new TextDecoder().decode(raw);
    raw.fill(0);
  }
  const ssh = PrivateExport.decode(value + "\n").keys[0].privKey.privKey;
  // Never publish the SSH public key or reuse a login identity for this purpose.
  const key = await crypto.subtle.importKey("raw", ssh.subarray(0, 32), "HKDF", false, ["deriveBits"]);
  ssh.fill(0);
  const seed = new Uint8Array(
    await crypto.subtle.deriveBits(
      { name: "HKDF", hash: "SHA-256", salt: new Uint8Array(32), info: registry },
      key,
      256,
    ),
  );
  const pair = xwing.keygen(seed);
  if (pair.secretKey !== seed && pair.secretKey.buffer !== seed.buffer) seed.fill(0);
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", pair.publicKey));
  pair.id = Array.from(hash, (b) => b.toString(16).padStart(2, "0")).join("");
  return pair;
}

// One independent KEM encapsulation per block, including retries. Bind the
// recipient, total length, upload identifier and position to each AES-GCM tag.
export async function transform(pair, action, context, index, input) {
  const parts = context.split(".");
  if (parts[0] !== "v1" || parts[2] !== pair.id || !Number.isSafeInteger(index) || index < 0) throw Error();
  const data = new Uint8Array(input),
    n = xwing.lengths.cipherText;
  const aad = text("TGVault/block/" + context + "/" + index);
  const seal = action === "seal";
  if (!seal && (action !== "open" || data.length < n + 28)) throw Error();
  const { cipherText, sharedSecret } = seal
    ? xwing.encapsulate(pair.publicKey)
    : { sharedSecret: xwing.decapsulate(data.subarray(0, n), pair.secretKey) };
  const key = await crypto.subtle.importKey("raw", sharedSecret, "AES-GCM", false, [
    seal ? "encrypt" : "decrypt",
  ]);
  sharedSecret.fill(0);
  const iv = seal ? random(12) : data.subarray(n, n + 12);
  const algorithm = { name: "AES-GCM", additionalData: aad, iv };
  if (!seal) return crypto.subtle.decrypt(algorithm, key, data.subarray(n + 12));
  try {
    const encrypted = await crypto.subtle.encrypt(algorithm, key, data);
    const frame = new Uint8Array(n + 12 + encrypted.byteLength);
    frame.set(cipherText);
    frame.set(iv, n);
    frame.set(new Uint8Array(encrypted), n + 12);
    return frame.buffer;
  } finally {
    data.fill(0);
  }
}
