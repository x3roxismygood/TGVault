// Runs before the bundled navigation fallback. Never keep private keys in the worker.
(() => {
  const block = 32 * 1024 * 1024;
  const header = "X-TGV-Context";
  const sealed = { "X-TGV-Sealed": "1" };
  const pattern = /^v[12]\.(\d+)\.([a-f0-9]{64})\.[a-f0-9]{32}$/;
  async function warning(event, key) {
    const client = event.clientId ? await self.clients.get(event.clientId) :
      (await self.clients.matchAll({ type: "window" }))[0];
    return client ? ask(client, "warning", key).catch(() => "TGVault") : "TGVault";
  }

  async function failure(event, key) {
    return Response.json({ code: 400, msg: await warning(event, key), data: null });
  }

  self.addEventListener("install", (event) => event.waitUntil(self.skipWaiting()));
  self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
  self.addEventListener("message", (e) => {
    if (e.data === "tgv-version") e.ports[0].postMessage(2);
  });

  function ask(client, action, context, index, buffer) {
    return new Promise((resolve, reject) => {
      const pair = new MessageChannel();
      const timer = setTimeout(() => {
        pair.port1.close();
        reject(new Error());
      }, 30000);
      pair.port1.onmessage = ({ data }) => {
        clearTimeout(timer);
        pair.port1.close();
        if (data === null) reject(new Error());
        else resolve(data);
      };
      client.postMessage(
        { tgv: 1, action, context, index, buffer },
        buffer ? [pair.port2, buffer] : [pair.port2],
      );
    });
  }

  function setSignature(headers, sealed) {
    headers.set("X-TGV-Signer", sealed.signer);
    headers.set("X-TGV-Signature", sealed.signature);
    headers.set("X-TGV-Sealed", "1");
  }

  async function send(event, path, chunk) {
    const req = event.request;
    const client = await self.clients.get(event.clientId);
    if (!client) return failure(event);
    const headers = new Headers(req.headers);
    if (path === "/api/v4/file/create") {
      const file = await req.clone().json();
      if (file.type === "folder") return fetch(req);
      const id = await ask(client, "active");
      if (!id) return fetch(req);
      headers.set("X-TGV-Key", id.key);
      headers.set("X-TGV-Signer", id.signer);
      const url = "/api/v4/file/upload";
      const plan = await fetch(url, { method: "PUT", headers, body: JSON.stringify({ uri: file.uri, size: 0 }) });
      const reply = await plan.clone().json();
      if (reply.code !== 0) return plan;
      const token = reply.data.session_id;
      if (!pattern.test(token)) return failure(event);
      const sealed = await ask(client, "seal", token, 0, new ArrayBuffer(0));
      setSignature(headers, sealed);
      const res = await fetch(url + "/" + token + "/0", { method: "POST", headers, body: sealed.frame });
      if ((await res.clone().json()).code !== 0) return res;
      return fetch("/api/v4/file/info?uri=" + encodeURIComponent(file.uri), { headers });
    }
    if (path === "/api/v4/file/upload") {
      const id = await ask(client, "active");
      if (id) {
        headers.set("X-TGV-Key", id.key);
        headers.set("X-TGV-Signer", id.signer);
      }
      return fetch(req, { headers });
    }
    const body = await req.arrayBuffer();
    let context, index;
    if (chunk) {
      context = chunk[1];
      index = Number(chunk[2]);
      if (!pattern.test(context)) {
        if (await ask(client, "active")) return failure(event, "restart");
        return fetch(req.url, { method: req.method, headers, body, signal: req.signal });
      }
      headers.set("X-TGV-Sealed", "1");
    } else {
      // Check the previous version before transmitting any bytes from the editor.
      const probe = new Headers(headers);
      probe.set("X-TGV-Plan", String(body.byteLength));
      const info = await fetch(req.url, { method: "PUT", headers: probe, signal: req.signal });
      const plan = await info.clone().json();
      if (plan.code !== 0) return info;
      context = plan.data;
      index = 0;
      if (!context) {
        if (await ask(client, "active")) return failure(event);
        return fetch(req.url, { method: req.method, headers, body, signal: req.signal });
      }
      if (!pattern.test(context)) return failure(event);
      headers.set(header, context);
    }
    const signed = await ask(client, "seal", context, index, body);
    setSignature(headers, signed);
    return fetch(req.url, {
      method: req.method,
      headers,
      body: signed.frame,
      signal: req.signal,
      redirect: "error",
    });
  }

  function rangeOf(range, size) {
    if (!range) return [0, size];
    const m = /^bytes=(\d*)-(\d*)$/.exec(range);
    if (!m || (!m[1] && !m[2])) return null;
    const start = m[1] ? Number(m[1]) : Math.max(0, size - Number(m[2]));
    const end = m[1] && m[2] ? Math.min(Number(m[2]) + 1, size) : size;
    return start < end ? [start, end] : null;
  }

  async function receive(event) {
    const req = event.request;
    const meta = await fetch(req.url, { method: "HEAD", headers: sealed, redirect: "error" });
    if (!meta.ok) return new Response(null, { status: meta.status });
    const context = meta.headers.get(header);
    const match = pattern.exec(context);
    if (!match) throw new Error();
    const size = Number(match[1]);
    const overhead = context.startsWith("v2.") ? 60 : 1148;
    const range = req.headers.get("Range");
    const span = rangeOf(range, size);
    if (!span) return new Response(null, { status: 416, headers: { "Content-Range": "bytes */" + size } });
    const [start, end] = span;
    const headers = new Headers(meta.headers);
    headers.delete(header);
    headers.set("Content-Length", end - start);
    if (range) headers.set("Content-Range", "bytes " + start + "-" + (end - 1) + "/" + size);
    const options = { headers, status: range ? 206 : 200 };
    if (req.method === "HEAD") return new Response(null, options);
    // Browser-initiated downloads sometimes have no initiating client ID.
    const windows = event.clientId
      ? [await self.clients.get(event.clientId)]
      : await self.clients.matchAll({ type: "window" });
    let client;
    for (const w of windows) {
      if (w && (await ask(w, "matches", context).catch(() => false))) {
        client = w;
        break;
      }
    }
    if (!client) throw new Error();
    let index = Math.floor(start / block);
    const abort = new AbortController();
    async function read() {
      const begin = index * (block + overhead);
      const n = Math.min(block, size - index * block);
      const resp = await fetch(req.url, {
        headers: { ...sealed, Range: "bytes=" + begin + "-" + (begin + n + overhead - 1) },
        signal: abort.signal,
        redirect: "error",
      });
      if (resp.status !== 206 || resp.headers.get(header) !== context) throw new Error();
      const plain = await ask(client, "open", context, index, await resp.arrayBuffer());
      if (plain.byteLength !== n) throw new Error();
      const offset = index++ * block;
      return new Uint8Array(
        plain,
        Math.max(0, start - offset),
        Math.min(n, end - offset) - Math.max(0, start - offset),
      );
    }
    // Authenticate the first frame before the browser starts saving a file.
    const first = await read();
    return new Response(
      new ReadableStream({
        start(controller) {
          if (first.length) controller.enqueue(first);
          if (index * block >= end) controller.close();
        },
        async pull(controller) {
          controller.enqueue(await read());
          if (index * block >= end) controller.close();
        },
        cancel() {
          abort.abort();
        },
      }),
      options,
    );
  }

  self.addEventListener("fetch", (event) => {
    const url = new URL(event.request.url),
      path = url.pathname;
    if (url.origin !== self.location.origin) return;
    // Workbox devolvería index.html al navegar a un enlace de descarga.
    if (path.startsWith("/content/")) {
      event.stopImmediatePropagation();
      return;
    }
    const method = event.request.method;
    const chunk = /^\/api\/v4\/file\/upload\/([^/]+)\/(\d+)$/.exec(path);
    if (
      (method === "POST" && (chunk || path === "/api/v4/file/create")) ||
      (method === "PUT" && ["/api/v4/file/upload", "/api/v4/file/content"].includes(path))
    ) {
      event.stopImmediatePropagation();
      event.respondWith(send(event, path, chunk).catch(() => failure(event)));
    } else if (path.startsWith("/private/") && ["GET", "HEAD"].includes(method)) {
      event.stopImmediatePropagation();
      event.respondWith(
        receive(event).catch(
          async () =>
            new Response(await warning(event), {
              status: 423,
              headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
            }),
        ),
      );
    }
  });
})();
// End TGVault worker
