import test from "node:test";
import assert from "node:assert/strict";
import { getKeys } from "micro-key-producer/ssh.js";
import { unlock, transform } from "./keys.mjs";

test("worker decrypts cross-part ranges only while unlocked", async () => {
  const pair = await unlock(getKeys(crypto.getRandomValues(new Uint8Array(32))).privateKey, "");
  const block = 32 * 1024 * 1024,
    size = block + 2,
    url = "https://example.org/private/test";
  const context = "v1." + size + "." + pair.id + "." + "b".repeat(32);
  const a = new Uint8Array(block),
    b = new Uint8Array([3, 4]);
  a.set([1, 2], block - 2);
  const blocks = await Promise.all([a, b].map((p, i) => transform(pair, "seal", context, i, p.buffer)));
  let locked = false,
    handler;
  const client = {
    async postMessage(data, [port]) {
      const { action, index, buffer, context } = data;
      if (action === "warning") port.postMessage("Desbloquea la clave");
      else if (action === "matches") port.postMessage(!locked);
      else port.postMessage(await transform(pair, action, context, index, buffer));
      port.close();
    },
  };
  globalThis.self = {
    location: new URL(url),
    clients: { get: async () => client },
    addEventListener(name, fn) {
      if (name === "fetch") handler = fn;
    },
  };
  globalThis.fetch = async (target, init) => {
    assert.equal(target, url);
    const headers = { "X-TGV-Context": context };
    if (init.method === "HEAD") return new Response(null, { headers });
    const range = init.headers.Range;
    const i = [
      "bytes=0-" + (blocks[0].byteLength - 1),
      "bytes=" + blocks[0].byteLength + "-" + (size + 2 * 1148 - 1),
    ].indexOf(range);
    assert.ok(i >= 0);
    return new Response(blocks[i], { headers, status: 206 });
  };
  await import("../drive/vault-worker.js");
  function read(range) {
    return new Promise((resolve) =>
      handler({
        request: new Request(url, { headers: { Range: range } }),
        clientId: "test",
        stopImmediatePropagation() {},
        respondWith: resolve,
      }),
    );
  }
  const span = "bytes=" + (block - 2) + "-" + (block + 1);
  const result = await read(span);
  assert.equal(result.status, 206);
  assert.equal(result.headers.get("Content-Length"), "4");
  assert.deepEqual([...new Uint8Array(await result.arrayBuffer())], [1, 2, 3, 4]);
  assert.equal((await read("bytes=" + size + "-")).status, 416);
  locked = true;
  const blocked = await read(span);
  assert.equal(blocked.status, 423);
  assert.equal(await blocked.text(), "Desbloquea la clave");
});
