import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInThisContext } from "node:vm";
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
        waitUntil() {},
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
  const last = 2 ** 28 - 1;
  const length = last * block + 1;
  const high = "v1." + length + "." + pair.id + "." + "a".repeat(32);
  const frame = await transform(pair, "seal", high, last, new Uint8Array([19]).buffer);
  globalThis.fetch = async (_, init) => {
    const headers = { "X-TGV-Context": high };
    if (init.method === "HEAD") return new Response(null, { headers });
    const first = BigInt(last) * BigInt(block + 1148);
    assert.equal(init.headers.Range, "bytes=" + first + "-" + (first + 1148n));
    return new Response(frame, { headers, status: 206 });
  };
  const tail = await read("bytes=-1");
  assert.deepEqual([...new Uint8Array(await tail.arrayBuffer())], [19]);
  assert.equal((await read("bytes=9007199254740993-")).status, 416);
  locked = true;
  const blocked = await read(span);
  assert.equal(blocked.status, 423);
  assert.equal(await blocked.text(), "Desbloquea la clave");
});

test("the worker reports delivered bytes, cancellation and truncated downloads", async () => {
  const url = "https://example.org/content/file";
  let id;
  const events = {}, updates = [];
  const client = {
    id: "client",
    postMessage(data, ports) {
      if (data.tgvDownload) updates.push(data);
      else {
        ports[0].postMessage(data.action === "matches" ? true : null);
        ports[0].close();
      }
    },
  };
  globalThis.self = {
    location: new URL(url),
    clients: { get: async () => client },
    addEventListener(name, fn) { events[name] = fn; },
  };
  runInThisContext(await readFile(new URL("../drive/vault-worker.js", import.meta.url), "utf8"));
  function start(path = url) {
    id = crypto.randomUUID();
    let response, pending;
    let ready;
    events.message({ data: { tgvStart: id }, source: client, ports: [{ postMessage(value) { ready = value; } }] });
    assert.equal(ready, id);
    events.fetch({
      request: new Request(path + "?transfer=" + id),
      clientId: "",
      stopImmediatePropagation() {},
      waitUntil(promise) { pending = promise; },
      respondWith(promise) { response = promise; },
    });
    assert.ok(response);
    return { response, pending, finished: navigator.locks.request("tgvault-transfers", () => {}) };
  }
  for (const n of [0, 3, 5]) {
    updates.length = 0;
    globalThis.fetch = async () => new Response(new Uint8Array(Math.min(n, 3)), {
      headers: { "Content-Length": String(n) },
    });
    const { response, finished } = start();
    const bytes = (await response).arrayBuffer();
    if (n === 5) await assert.rejects(bytes);
    else assert.equal((await bytes).byteLength, n);
    await finished;
    assert.equal(updates.at(-1).state, n === 5 ? "error" : "delivered");
    assert.equal(updates.at(-1).loaded, Math.min(n, 3));
    assert.ok(updates.every(update => update.tgvDownload === id));
  }
  updates.length = 0;
  globalThis.fetch = async () => new Response(new ReadableStream({}), { headers: { "Content-Length": "1" } });
  const cancelled = start();
  const body = await cancelled.response;
  assert.equal(cancelled.pending, undefined);
  events.message({ data: { tgvCancel: id }, source: client });
  await assert.rejects(body.arrayBuffer());
  await cancelled.finished;
  assert.equal(updates.at(-1).state, "cancelled");
  updates.length = 0;
  const context = "v2.1." + "a".repeat(64) + "." + "b".repeat(32);
  globalThis.fetch = async (_, options) => new Response(new Uint8Array(61), {
    headers: { "X-TGV-Context": context }, status: options.method === "HEAD" ? 200 : 206,
  });
  const corrupted = start("https://example.org/private/file");
  assert.equal((await corrupted.response).status, 423);
  await corrupted.finished;
  assert.equal(updates.at(-1).state, "error");
  assert.equal(updates.at(-1).error, "corrupt");
  assert.ok(!JSON.stringify(updates).includes(context));
});
