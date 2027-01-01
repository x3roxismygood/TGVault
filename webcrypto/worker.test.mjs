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

test("resume verifies the selected file and sends only missing blocks", async () => {
  const { upload } = await import("./upload.mjs");
  const session = { chunk_size: 2, session_id: "id" };
  const file = raw => Object.assign(new Blob([raw]), { lastModified: 1 });
  let confirmed = 0, cached;
  const sent = [];
  const task = { file: file("abcdef"), session };
  const uploader = {
    task, cancelToken: { token: { throwIfRequested() {} } }, MAX_RETRIES: 0,
    getProgressInfoItem: (loaded, size) => ({loaded, size}),
    subscriber: { onProgress() {} },
    updateLocalCache() {
      assert.equal(task.chunkProgress.length, 1);
      cached = structuredClone(task.session);
    },
  };
  const send = async (id, {chunk, index}) => {
    assert.equal(id, "id");
    assert.equal(index, confirmed);
    if (confirmed === 1 && sent.length === 1) {
      sent.push("pause");
      throw Error("offline");
    }
    sent.push(await chunk.text());
    return {complete: ++confirmed === 3};
  };
  const run = () => upload(uploader, send, async () => ({ received: confirmed }), () => {}, { integrity: "mismatch" });
  await assert.rejects(run(), /offline/);
  task.session = cached;
  task.file = file("axcdef");
  await assert.rejects(run(), /mismatch/);
  task.file = file("abcdef");
  await run();
  assert.deepEqual(sent, ["ab", "pause", "cd", "ef"]);
});

test("a lost HTTP response does not send an accepted frame twice", async () => {
  const { upload } = await import("./upload.mjs");
  const file = new Blob(["abcd"]);
  const task = { file, session: { chunk_size: 2, session_id: "id" } };
  const uploader = {
    task, cancelToken: { token: { throwIfRequested() {} } }, MAX_RETRIES: 1,
    getProgressInfoItem: (loaded, size) => ({loaded, size}),
    subscriber: { onProgress() {} }, updateLocalCache() {},
  };
  const sent = [];
  let received = 0;
  const status = async () => received === 2 ? {complete: true} : { received };
  const send = async (id, {index}) => {
    sent.push(index);
    if (index === received) {
      received++;
      throw Error("offline");
    }
    return status();
  };
  await upload(uploader, send, status, () => {}, {integrity: "mismatch"});
  assert.deepEqual(sent, [0, 1]);
});

test("local acceptance, a retry and an unconfirmed final frame do not finish an upload", async () => {
  const { Transfer } = await import("./transfers.mjs");
  const row = new Transfer("upload", { name: "test", size: 10 });
  row.uploaded({ complete: true, server: 10, pending: 2, confirmed: 0, sending: 5 });
  assert.equal(row.loaded, 5);
  row.uploaded({ complete: true, server: 10, pending: 2, confirmed: 0, sending: 0, retry: 10 });
  assert.equal(row.loaded, 5);
  row.uploaded({ complete: true, server: 10, pending: 1, confirmed: 5, sending: 5 });
  assert.ok(row.percent < 100);
  assert.equal(row.confirmed, 5);
  assert.equal(row.server, 10);
  row.uploaded({ complete: true, server: 10, pending: 0, confirmed: 10 });
  assert.equal(row.percent, 100);
  assert.equal(row.state, "completed");
  const empty = new Transfer("upload", { name: "empty", size: 0 });
  empty.uploaded({ complete: true });
  assert.equal(empty.percent, 0);
  empty.uploaded({ complete: true, pending: 0, confirmed: 0, server: 0 });
  assert.equal(empty.percent, 100);
});

test("only browser delivery of the full length finishes a download", async () => {
  const { Transfer } = await import("./transfers.mjs");
  const row = new Transfer("download", { name: "test", size: 10 });
  row.worker({ state: "downloading", loaded: 0 });
  row.downloaded({ state: "sent", received: 10, sent: 10 }, true);
  assert.ok(row.percent < 100);
  row.worker({ state: "decrypting", loaded: 5 });
  assert.ok(row.percent < 100);
  row.worker({ state: "delivered", loaded: 5 });
  assert.equal(row.state, "error");
  assert.ok(row.percent < 100);
  const good = new Transfer("download", { name: "test", size: 10 });
  good.worker({ state: "delivered", loaded: 10 });
  assert.equal(good.state, "delivered");
  assert.equal(good.percent, 100);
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
test("active transfers and recent UUID downloads stay visible above past jobs", async () => {
  const { transfers } = await import("./transfers.mjs");
  const rows = [
    { id: "c-192", started: 7, ended: 8 },
    { id: 1, started: 10, ended: 11 },
    { id: "a-42", started: 3 },
  ];
  rows.sort(transfers.compare("default"));
  assert.deepEqual(rows.map(row => row.started), [3, 10, 7]);
  rows.sort(transfers.compare("reverse"));
  assert.deepEqual(rows.map(row => row.started), [3, 7, 10]);
});
