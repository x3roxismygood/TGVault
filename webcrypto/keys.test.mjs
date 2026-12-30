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
