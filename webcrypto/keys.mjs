import { getKeys, PrivateExport } from "micro-key-producer/ssh.js";
import { ml_kem768_x25519 as xwing } from "@noble/post-quantum/hybrid.js";

import { ed25519 } from "@noble/curves/ed25519.js";
import { argon2idAsync } from "@noble/hashes/argon2.js";
import { hkdf } from "@noble/hashes/hkdf.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex as hex, hexToBytes as raw, concatBytes } from "@noble/hashes/utils.js";
import { CipherSuite, KDF_HKDF_SHA256, AEAD_AES_256_GCM } from "hpke";
import { KEM_MLKEM768_X25519 } from "@panva/hpke-noble";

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
  return keyPair(seed, "ssh");
}

function keyPair(seed, method) {
  const pair = xwing.keygen(seed);
  pair.method = method;
  if (pair.secretKey !== seed && pair.secretKey.buffer !== seed.buffer) seed.fill(0);
  pair.id = hex(sha256(pair.publicKey));
  return pair;
}

export async function passwordKey(password, instance) {
  if ([...password].length < 14) throw Error("Usa al menos 14 caracteres.");
  const input = text(password);
  try {
    const secret = await argon2idAsync(input, raw(instance), { t: 3, p: 4, m: 65536, dkLen: 32 });
    try {
      const pair = keyPair(hkdf(sha256, secret, undefined, text("TGVault/password/backup/v1"), 32), "password");
      pair.instance = instance;
      pair.blockKey = hkdf(sha256, secret, undefined, text("TGVault/password/files/v1"), 32);
      return pair;
    } finally {
      secret.fill(0);
    }
  } finally {
    input.fill(0);
  }
}

export async function passkey(create, provider = navigator.credentials) {
  const first = text("TGVault/passkey/v1");
  const extensions = { prf: { eval: { first } } };
  const unsupported = "Esta llave o navegador no admite PRF. Usa otra llave compatible o una clave SSH.";
  const allowCredentials = [];
  if (create) {
    const name = "TGVault " + hex(random(4));
    const credential = await provider.create({ publicKey: {
      challenge: random(32), rp: { name: "TGVault" },
      user: { id: random(32), name, displayName: name },
      pubKeyCredParams: [-7, -257].map(alg => ({ type: "public-key", alg })),
      authenticatorSelection: { residentKey: "required", userVerification: "required" },
      extensions,
    }});
    if (credential?.getClientExtensionResults().prf?.enabled === false) throw Error(unsupported);
    allowCredentials.push({ type: "public-key", id: credential.rawId });
  }
  // La PRF solo se usa localmente. Comprueba que la llave se puede volver a abrir.
  const credential = await provider.get({ publicKey: {
    challenge: random(32), userVerification: "required", allowCredentials, extensions,
  }});
  const result = credential?.getClientExtensionResults().prf?.results?.first;
  if (result?.byteLength !== 32) throw Error(unsupported);
  const bytes = new Uint8Array(result);
  try {
    return keyPair(hkdf(sha256, bytes, undefined, text("TGVault/passkey/X-Wing/v1"), 32), "passkey");
  } finally {
    bytes.fill(0);
  }
}

// One independent KEM encapsulation per block, including retries. Bind the
// recipient, total length, upload identifier and position to each AES-GCM tag.
export async function transform(pair, action, context, index, input) {
  const parts = context.split(".");
  if (parts[2] !== pair.id || !Number.isSafeInteger(index) || index < 0) throw Error();
  if (parts[0] !== (pair.instance ? "v2" : "v1")) throw Error();
  const data = new Uint8Array(input),
    n = xwing.lengths.cipherText;
  const aad = text("TGVault/block/" + context + "/" + index);
  const seal = action === "seal";
  if (!seal && (action !== "open" || (!pair.instance && data.length < n + 28))) throw Error();
  if (pair.instance) {
    if (!seal && data.length < 60) throw Error();
    const salt = seal ? random(32) : data.subarray(0, 32);
    const iv = seal ? random(12) : data.subarray(32, 44);
    const key = hkdf(sha256, pair.blockKey || pair.secretKey, salt, aad, 32);
    try {
      return await aes(key, iv, aad, data, seal, salt);
    } finally {
      key.fill(0);
      if (seal) data.fill(0);
    }
  }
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

async function aes(secret, iv, additionalData, data, seal, salt) {
  const alg = { name: "AES-GCM", iv, additionalData };
  const key = await crypto.subtle.importKey("raw", secret, "AES-GCM", false, ["encrypt", "decrypt"]);
  if (!seal) return crypto.subtle.decrypt(alg, key, data.subarray(salt.length + 12));
  const ct = await crypto.subtle.encrypt(alg, key, data);
  return concatBytes(salt, iv, new Uint8Array(ct)).buffer;
}

const recovery = text("TGVault recovery v1\n");
const masterHeader = text("TGVault master.key v1\n");

async function protect(header, data, pass, seal) {
  if ([...pass].length < 14) throw Error("Usa al menos 14 caracteres.");
  const salt = seal ? random(16) : data.subarray(0, 16);
  const iv = seal ? random(12) : data.subarray(16, 28);
  const key = await argon2idAsync(text(pass), salt, { t: 3, p: 4, m: 65536, dkLen: 32 });
  try {
    const body = new Uint8Array(await aes(key, iv, header, data, seal, salt));
    return seal ? concatBytes(header, body) : body;
  } finally {
    key.fill(0);
    if (seal) data.fill(0);
  }
}

export function enhanced(instance, secretKey = random(32)) {
  const proof = hkdf(sha256, secretKey, raw(instance), text("TGVault/v2/possession"), 32);
  const publicKey = ed25519.getPublicKey(proof);
  return { instance, proof, publicKey, secretKey, id: hex(sha256(publicKey)) };
}

export function pack(pair, generation, master, pass) {
  const data = concatBytes(raw(pair.instance), raw(generation), pair.secretKey, raw(master));
  return protect(recovery, data, pass, true);
}

export function wrapMaster(master, pass) {
  return protect(masterHeader, raw(master), pass, true);
}

export async function recover(copy, pass) {
  const header = copy.length === recovery.length + 140 ? recovery : masterHeader;
  if (!header.every((v, i) => copy[i] === v)) throw Error();
  const data = await protect(header, copy.subarray(header.length), pass, false);
  try {
    if (header === masterHeader && data.length === 32) return { master: hex(data) };
    if (data.length !== 96) throw Error();
    return {
      ...enhanced(hex(data.subarray(0, 16)), data.slice(32, 64)),
      generation: hex(data.subarray(16, 32)),
      master: hex(data.subarray(64)),
    };
  } finally {
    data.fill(0);
  }
}

const suite = new CipherSuite(KEM_MLKEM768_X25519, KDF_HKDF_SHA256, AEAD_AES_256_GCM);

async function unseal(pair, payload, info) {
  const key = await suite.DeserializePrivateKey(pair.secretKey.slice());
  return suite.Open(key, payload.subarray(0, 1120), payload.subarray(1120), { info });
}

const headers = {
  ssh: text("TGVault index v2\n"),
  password: text("TGVault password v1\n"),
  passkey: text("TGVault passkey v1\n"),
};

export function archiveInfo(archive) {
  for (const [method, header] of Object.entries(headers)) {
    if (header.every((v, i) => archive[i] === v)) {
      return { method, instance: hex(archive.slice(header.length, header.length + 16)),
        info: archive.subarray(0, header.length + 48) };
    }
  }
  return { method: "legacy" };
}

export async function restore(pair, archive) {
  const { info } = archiveInfo(archive);
  let body;
  if (info) {
    if (hex(info.slice(-32)) !== pair.id) throw Error("La copia requiere otra clave.");
    body = await unseal(pair, archive.subarray(info.length), info);
  } else {
    if (!pair.master) throw Error("Abre la copia de recuperación de la base de datos.");
    body = raw(pair.master);
  }
  const payload = concatBytes(text("TGVault restore\n"), body);
  body.fill(0);
  return payload;
}

export function signingKey() {
  const secretKey = random(32);
  return { secretKey, publicKey: hex(ed25519.getPublicKey(secretKey)) };
}

export function signFrame(key, context, index, frame) {
  const hash = hex(sha256(new Uint8Array(frame)));
  const message = text("TGVault/frame/" + context + "/" + index + "/" + frame.byteLength + "/" + hash);
  return hex(ed25519.sign(message, key.secretKey));
}

export async function answer(challenge, current, next) {
  const reply = { ticket: challenge.ticket };
  for (const [name, pair] of [["current", current], ["next", next]]) {
    if (!pair?.id) continue;
    const message = text(name + "/" + challenge.challenge);
    if (pair.proof) {
      reply[name] = hex(ed25519.sign(message, pair.proof));
    } else {
      const secret = await unseal(pair, raw(challenge[name]), message);
      reply[name] = hex(hmac(sha256, secret, message));
      secret.fill(0);
    }
  }
  if (next?.master) {
    const key = hkdf(sha256, raw(next.master), undefined, text("TGVault/recovery"), 32);
    reply.master = hex(hmac(sha256, key, text(challenge.challenge)));
    key.fill(0);
  }
  return reply;
}
