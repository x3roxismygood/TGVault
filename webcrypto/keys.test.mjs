import test from "node:test";
import assert from "node:assert/strict";
import { getKeys } from "micro-key-producer/ssh.js";
import { generate, unlock, transform } from "./keys.mjs";

test("encrypted backup, OpenSSH import and independent authenticated frames", async () => {
  const pass = crypto.randomUUID();
  const backup = await generate(pass);
  assert.ok(!backup.includes("PRIVATE KEY") && !backup.includes(pass));
  await assert.rejects(unlock(backup, pass + "!"));
  const pair = await unlock(backup, pass);
  const reopened = await unlock(backup, pass);
  const other = await unlock(getKeys(crypto.getRandomValues(new Uint8Array(32))).privateKey, "");
  assert.notEqual(pair.id, other.id);
  for (const size of [0, 31, 8192]) {
    const context = "v1." + size + "." + pair.id + "." + "a".repeat(32);
    const plain = crypto.getRandomValues(new Uint8Array(size));
    const seal = () => transform(pair, "seal", context, 0, plain.slice().buffer);
    const frame = await seal();
    assert.equal(frame.byteLength, size + 1148);
    assert.notDeepEqual(await seal(), frame);
    assert.deepEqual(new Uint8Array(await transform(reopened, "open", context, 0, frame)), plain);
    await assert.rejects(transform(other, "open", context, 0, frame));
    await assert.rejects(transform(pair, "open", context, 1, frame));
    await assert.rejects(transform(pair, "open", context.slice(0, -1) + "b", 0, frame));
    new Uint8Array(frame)[frame.byteLength - 1] ^= 1;
    await assert.rejects(transform(pair, "open", context, 0, frame));
  }
});

test("recovery file and v2 frames bind the key, size and position", async () => {
  const { enhanced, pack, recover } = await import("./keys.mjs");
  const pass = crypto.randomUUID(), instance = "f".repeat(32);
  const key = await enhanced(instance);
  const copy = await pack(key, "a".repeat(32), "b".repeat(64), pass);
  await assert.rejects(recover(copy, pass + "!"));
  const opened = await recover(copy, pass);
  assert.equal(opened.id, key.id);
  assert.equal(opened.master, "b".repeat(64));
  const other = await enhanced(instance);
  for (const size of [0, 3, 4096]) {
    const context = "v2." + size + "." + key.id + "." + instance;
    const raw = crypto.getRandomValues(new Uint8Array(size));
    const seal = () => transform(key, "seal", context, 0, raw.slice().buffer);
    const frame = await seal();
    assert.equal(frame.byteLength, size + 60);
    assert.notDeepEqual(await seal(), frame);
    const open = (pair, index, input) => transform(pair, "open", context, index, input);
    assert.deepEqual(new Uint8Array(await open(opened, 0, frame)), raw);
    await assert.rejects(open(other, 0, frame));
    await assert.rejects(open(opened, 1, frame));
    await assert.rejects(open(opened, 0, frame.slice(1)));
    new Uint8Array(frame)[0] ^= 1;
    await assert.rejects(open(opened, 0, frame));
  }
  copy[copy.length - 1] ^= 1;
  await assert.rejects(recover(copy, pass));
});

test("la contraseña abre los bloques de su base de datos sin archivo adicional", async () => {
  const { passwordKey } = await import("./keys.mjs");
  const pass = crypto.randomUUID(), instance = "ab".repeat(16);
  const a = await passwordKey(pass, instance), b = await passwordKey(pass, instance);
  assert.equal(a.id, b.id);
  assert.notEqual(a.id, (await passwordKey(pass, "01".repeat(16))).id);
  assert.notEqual(a.id, (await passwordKey(pass + "x", instance)).id);
  assert.equal(a.publicKey.length, 1216);
  await assert.rejects(passwordKey("corta", instance));
  const context = "v2.3." + a.id + "." + instance;
  const frame = await transform(a, "seal", context, 0, Uint8Array.of(1,2,3).buffer);
  assert.deepEqual(new Uint8Array(await transform(b, "open", context, 0, frame)), Uint8Array.of(1,2,3));
});

test("la llave exige PRF y comprueba la misma credencial después del registro", async () => {
  const { passkey } = await import("./keys.mjs");
  const rawId = Uint8Array.of(2, 1, 0).buffer;
  const secret = crypto.getRandomValues(new Uint8Array(32));
  const provider = {
    create: async () => ({ rawId, getClientExtensionResults: () => ({prf:{enabled:true}}) }),
    get: async ({publicKey}) => {
      assert.equal(publicKey.userVerification, "required");
      assert.deepEqual(publicKey.allowCredentials[0].id, rawId);
      return {rawId, getClientExtensionResults: () => ({prf:{results:{first:secret.slice().buffer}}})};
    }
  };
  const key = await passkey(true, provider);
  assert.equal(key.id, (await passkey(true, provider)).id);
  provider.get = async () => ({rawId, getClientExtensionResults: () => ({prf:{}})});
  await assert.rejects(passkey(true, provider), /PRF/);
});

test("large positions and final short frames in both formats", async () => {
  const { enhanced } = await import("./keys.mjs");
  const instance = "f".repeat(32);
  const ssh = await unlock(getKeys(crypto.getRandomValues(new Uint8Array(32))).privateKey, "");
  for (const [version, pair] of [["v1", ssh], ["v2", await enhanced(instance)]]) {
    for (const index of [9998, 9999, 10000, 149011, 2980232, 2 ** 28 - 1]) {
      const size = index * 32 * 1024 ** 2 + 1;
      const context = [version, size, pair.id, instance].join(".");
      const seal = () => transform(pair, "seal", context, index, Uint8Array.of(42).buffer);
      const frame = await seal();
      assert.notDeepEqual(await seal(), frame);
      assert.deepEqual(await transform(pair, "open", context, index, frame), Uint8Array.of(42).buffer);
      await assert.rejects(transform(pair, "open", context, index - 1, frame));
      await assert.rejects(transform(pair, "open", context, 2 ** 53, frame));
      await assert.rejects(transform(pair, "open", context, index, frame.slice(0, -1)));
    }
  }
});

test("SHA-256 after complete transfers at the block boundary", async () => {
  const { createHash } = await import("node:crypto");
  const { enhanced } = await import("./keys.mjs");
  const ssh = await unlock(getKeys(crypto.getRandomValues(new Uint8Array(32))).privateKey, "");
  const block = 32 * 1024 ** 2;
  for (const [version, pair] of [["standard", null], ["v1", ssh], ["v2", await enhanced("c".repeat(32))]]) {
    for (const size of [0, 1, block - 1, block, block + 1]) {
      const expected = createHash("sha256"), restored = createHash("sha256");
      const context = [version, size, pair?.id, "d".repeat(32)].join(".");
      for (let i = 0; i < Math.max(1, Math.ceil(size / block)); i++) {
        const part = new Uint8Array(Math.min(block, size - i * block)).fill(i + 1);
        expected.update(part);
        if (pair) {
          const frame = await transform(pair, "seal", context, i, part.buffer);
          restored.update(new Uint8Array(await transform(pair, "open", context, i, frame)));
        } else {
          restored.update(part);
        }
      }
      assert.equal(restored.digest("hex"), expected.digest("hex"));
    }
  }
});
