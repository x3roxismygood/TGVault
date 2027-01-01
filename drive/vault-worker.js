// Never keep private keys in the worker.
(() => {
  const block = 32 * 1024 * 1024;
  const header = "X-TGV-Context";
  const sealed = { "X-TGV-Sealed": "1", "X-TGV-Worker": "3" };
  const pattern = /^v[12]\.(\d+)\.([a-f0-9]{64})\.[a-f0-9]{32}$/;
  async function warning(event, key) {
    const client = event.clientId ? await self.clients.get(event.clientId) :
      (await self.clients.matchAll({ type: "window" }))[0];
    return client ? ask(client, "warning", key).catch(() => "TGVault") : "TGVault";
  }

  async function failure(event, key) {
    return Response.json({ code: 400, msg: await warning(event, key), data: null });
  }

  // El nuevo worker espera a que el anterior entregue el último bloque.
  const transfers = "tgvault-transfers";
  async function install() {
    if (self.registration.active) {
      // Deja que termine la respuesta y que entre el siguiente bloque de la subida.
      let busy;
      do {
        await new Promise(resolve => setTimeout(resolve, 1000));
        const { held } = await navigator.locks.query();
        busy = held.some(lock => lock.name === transfers);
      } while (busy);
    }
    await self.skipWaiting();
  }
  self.addEventListener("install", (event) => event.waitUntil(install()));

  async function activate() {
    await self.clients.claim();
    for (const name of await caches.keys()) {
      if (name.startsWith("workbox-") && name.endsWith("-" + self.registration.scope)) {
        await caches.delete(name);
      }
    }
  }
  self.addEventListener("activate", (event) => event.waitUntil(activate()));
  const downloads = new Map();
  const transferId = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  self.addEventListener("message", (e) => {
    if (e.data === "tgv-claim") e.waitUntil(self.clients.claim());
    if (e.data === "tgv-version") e.ports[0].postMessage(2);
    // Las descargas del navegador no siempre traen el clientId de la pestaña.
    const id = e.data?.tgvStart;
    if (transferId.test(id) && e.source?.id && !downloads.has(id)) {
      downloads.set(id, {
        client: e.source, abort: new AbortController(),
        timer: setTimeout(() => downloads.delete(id), 30000),
      });
      e.ports[0]?.postMessage(id);
    }
    const job = downloads.get(e.data?.tgvCancel);
    if (job && e.source?.id === job.client.id) job.abort.abort();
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
    headers.set("X-TGV-Worker", "3");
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
    if (!m || (!m[1] && !m[2]) || m[1].length > 20 || m[2].length > 20) return null;
    const clamp = value => BigInt(value) >= BigInt(size) ? size : Number(value);
    const start = m[1] ? clamp(m[1]) : size - clamp(m[2]);
    const end = m[1] && m[2] ? clamp(BigInt(m[2]) + 1n) : size;
    return start < end ? [start, end] : null;
  }

  async function receive(event, job) {
    const req = event.request;
    const abort = job?.abort ?? new AbortController();
    const meta = await fetch(req.url, { method: "HEAD", headers: sealed, redirect: "error", signal: abort.signal });
    if (!meta.ok) return new Response(null, { status: meta.status });
    const context = meta.headers.get(header);
    const match = pattern.exec(context);
    if (!match) throw new Error();
    const size = Number(match[1]);
    if (!Number.isSafeInteger(size)) throw new Error();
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
    const windows = job ? [job.client] : event.clientId
      ? [await self.clients.get(event.clientId)]
      : await self.clients.matchAll({ type: "window" });
    let client;
    for (const w of windows) {
      if (w && (await ask(w, "matches", context).catch(() => false))) {
        client = w;
        break;
      }
    }
    if (!client) throw Error("locked");
    let index = Math.floor(start / block);
    async function read() {
      const begin = BigInt(index) * BigInt(block + overhead);
      const n = Math.min(block, size - index * block);
      const resp = await fetch(req.url, {
        headers: {
          ...sealed,
          ...(job && (index + 1) * block < end ? { "X-TGV-Next": "1" } : {}),
          Range: "bytes=" + begin + "-" + (begin + BigInt(n + overhead - 1)),
        },
        signal: abort.signal,
        redirect: "error",
      });
      if (resp.status !== 206) throw Error(resp.headers.get("X-TGV-Error") || (resp.status === 410 ? "expired" : "failed"));
      if (resp.headers.get(header) !== context) throw Error("corrupt");
      const frame = await resp.arrayBuffer();
      if (frame.byteLength !== n + overhead) throw Error("corrupt");
      job?.report("decrypting");
      const plain = await ask(client, "open", context, index, frame).catch(() => { throw Error("corrupt"); });
      if (plain.byteLength !== n) throw Error("corrupt");
      const offset = index++ * block;
      return new Uint8Array(
        plain,
        Math.max(0, start - offset),
        Math.min(n, end - offset) - Math.max(0, start - offset),
      );
    }
    // Authenticate the first frame before the browser starts saving a file.
    let first = await read();
    return new Response(
      new ReadableStream({
        start(controller) {
          if (first.length) controller.enqueue(first);
          first = null;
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

  function transfer(event, run, id) {
    const job = downloads.get(id);
    let loaded = 0, last = 0;
    if (job) {
      clearTimeout(job.timer);
      job.report = (state, error) => job.client.postMessage({ tgvDownload: id, loaded, state, error });
      job.report("downloading");
    }
    event.respondWith(new Promise((resolve, reject) => {
      // Chromium limita la duración del evento a cinco minutos. El bloqueo
      // protege el flujo hasta el último byte sin prolongar el evento fetch.
      navigator.locks.request(transfers, { mode: "shared" }, async () => {
        const response = await run(job);
        if (job && !response.ok) {
          job.report("error", response.headers.get("X-TGV-Error") || (response.status === 410 ? "expired" : "failed"));
          return resolve(new Response(null, { status: 204 }));
        }
        if (!response.body) return resolve(response);
        // respondWith termina al entregar las cabeceras, antes de consumir el cuerpo.
        const size = Number(response.headers.get("Content-Length"));
        const { readable, writable } = new TransformStream(job ? {
          transform(chunk, controller) {
            loaded += chunk.byteLength;
            if (loaded > size) throw Error("corrupt");
            controller.enqueue(chunk);
            if (performance.now() - last >= 200) {
              job.report("downloading");
              last = performance.now();
            }
          },
          flush() {
            if (loaded !== size) throw Error("corrupt");
          },
        } : undefined);
        resolve(new Response(readable, response));
        await response.body.pipeTo(writable, { signal: job?.abort.signal });
        job?.report("delivered");
      }).catch(err => {
        if (!job) return reject(err);
        const cancelled = err?.name === "AbortError" || job.abort.signal.aborted;
        const reason = ["expired", "corrupt", "locked", "missing", "storage", "offline"].includes(err?.message) ? err.message : "failed";
        job.report(cancelled ? "cancelled" : "error", cancelled ? undefined : reason);
        resolve(new Response(null, { status: cancelled ? 204 : 423 }));
      }).finally(() => {
        if (job) downloads.delete(id);
      });
    }));
  }

  self.addEventListener("fetch", (event) => {
    const url = new URL(event.request.url),
      path = url.pathname;
    if (url.origin !== self.location.origin) return;
    const id = event.request.method === "GET" ? url.searchParams.get("transfer") : null;
    if (path.startsWith("/content/")) {
      event.stopImmediatePropagation();
      if (downloads.has(id)) {
        transfer(event, job => fetch(event.request.url, {
          headers: event.request.headers, signal: job.abort.signal, redirect: "error",
        }), id);
      }
      return;
    }
    const method = event.request.method;
    const chunk = /^\/api\/v4\/file\/upload\/([^/]+)\/(\d+)$/.exec(path);
    if (
      (method === "POST" && (chunk || path === "/api/v4/file/create")) ||
      (method === "PUT" && ["/api/v4/file/upload", "/api/v4/file/content"].includes(path))
    ) {
      event.stopImmediatePropagation();
      transfer(event, () => send(event, path, chunk).catch(() => failure(event)));
    } else if (path.startsWith("/private/") && ["GET", "HEAD"].includes(method)) {
      event.stopImmediatePropagation();
      transfer(event, job => job ? receive(event, job) :
        receive(event).catch(
          async () =>
            new Response(await warning(event), {
              status: 423,
              headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
            }),
        ), id,
      );
    }
  });
})();
// End TGVault worker
