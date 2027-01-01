let t, number, badge, timer, revision = 0;
const listeners = new Set();
const history = new Map();
const done = new Set(["completed", "delivered", "unconfirmed", "error", "cancelled"]);
const errors = {
  missing: "missingBlock", corrupt: "integrity", storage: "transferStorage",
  offline: "offline", expired: "expiredLink", failed: "failed", locked: "unlock",
};

function notify() {
  revision++;
  for (const listener of listeners) listener();
  updateBadge();
}

function bytes(value) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return number.format(value) + " " + units[i];
}

function duration(seconds) {
  const pad = n => String(n).padStart(2, "0");
  if (!Number.isFinite(seconds)) return "—";
  const n = Math.max(0, Math.floor(seconds));
  return (n >= 3600 ? Math.floor(n / 3600) + ":" : "") + pad(Math.floor(n / 60) % 60) + ":" + pad(n % 60);
}

export class Transfer {
  constructor(direction, file) {
    this.direction = direction;
    this.name = file.name;
    this.total = file.size;
    this.state = "preparing";
    this.loaded = this.read = this.server = this.confirmed = this.sending = 0;
    this.received = this.sent = this.browser = 0;
    this.started = performance.now();
    this.samples = [[this.started, 0]];
    this.nextPoll = this.failures = this.base = 0;
  }

  get percent() {
    if (this.state === "completed" || this.state === "delivered") return 100;
    return this.total ? Math.min(99, Math.floor(this.loaded / this.total * 100)) : 0;
  }

  advance(bytes) {
    if (Number.isSafeInteger(bytes)) this.loaded = Math.max(this.loaded, Math.min(this.total, bytes));
  }

  finish(state, reason) {
    if (this.ended !== undefined) return;
    this.state = state;
    this.reason = reason;
    this.ended = performance.now();
    this.frame?.remove();
    this.frame = null;
    this.resume();
    this.poll = this.cancel = null;
    if (state !== "error" && state !== "cancelled") this.retry = null;
    if (history.get(this.id) !== this) return;
    this.render();
    const previous = [...history.values()].filter(item => item.ended !== undefined);
    for (const old of previous.slice(0, -20)) history.delete(old.id);
    notify();
  }

  uploaded(status) {
    if (this.ended !== undefined) return;
    if (status.expired) return this.finish("error", "expiredUpload");
    this.nextPoll = performance.now() + 1000;
    if (status.complete) {
      this.accepted = true;
      this.server = this.total;
    }
    this.server = Math.max(this.server, Math.min(this.total, status.server ?? 0));
    this.confirmed = Math.max(this.confirmed, Math.min(this.total, status.confirmed ?? 0));
    this.sending = Math.min(this.total - this.confirmed, status.sending ?? 0);
    this.advance(this.confirmed + this.sending);
    if (this.accepted && status.pending === 0 && status.confirmed === this.total)
      return this.finish("completed");
    this.reason = errors[status.error];
    if (status.error === "corrupt" && this.accepted) return this.finish("error", this.reason);
    if (this.paused || this.verifying) return;
    if (status.retry || status.error || status.full || status.wait)
      this.state = status.retry ? "retrying" : "waiting";
    else if (this.accepted || this.sending) this.state = this.sending ? "sending" : "queued";
    else if (this.state !== "verifying") this.state = "uploading";
  }

  downloaded(status, controlled) {
    this.received = Math.max(this.received, Math.min(this.total, status.received ?? 0));
    this.sent = Math.max(this.sent, Math.min(this.total, status.sent ?? 0));
    if (this.ended !== undefined) return this.render();
    this.advance(Math.max(this.received, this.sent));
    if (status.state === "error" || status.state === "cancelled")
      return this.finish(status.state, errors[status.error]);
    if (status.state === "preparing") return;
    if (status.state === "sent") {
      if (!controlled || !this.notified) return this.finish("unconfirmed");
      this.state = "verifying";
    } else if (status.state === "retrying") this.state = "retrying";
    else if (this.state !== "decrypting") this.state = "downloading";
  }

  worker({ state, loaded, error }) {
    if (this.ended !== undefined) return;
    this.notified = true;
    this.browser = Math.max(this.browser, Math.min(this.total, loaded ?? 0));
    this.advance(this.browser);
    if (state === "delivered" && loaded !== this.total) return this.finish("error", "integrity");
    if (state === "delivered" && this.sent < this.total) this.poll?.().catch(() => {});
    if (done.has(state)) return this.finish(state, errors[error]);
    this.state = state;
  }

  resume() {
    this.paused = false;
    this.wake?.();
    this.wake = null;
  }

  async checkpoint() {
    if (!this.paused) return;
    this.state = "paused";
    await new Promise(resolve => { this.wake = resolve; });
    if (this.ended === undefined) this.state = this.verifying ? "verifying" : "uploading";
  }

  async refresh(now) {
    if (!this.poll || this.busy || this.nextPoll > now || this.verifying || (this.throttled && !this.paused)) return;
    this.busy = true;
    try {
      await this.poll();
      this.failures = 0;
    } catch {
      this.failures++;
      if (this.failures >= 4 && (this.accepted || !this.notified && this.direction === "download"))
        this.finish("error", "checkConnection");
    } finally {
      this.nextPoll = performance.now() + (this.failures ? 1000 * 2 ** Math.min(this.failures, 4) : 900);
      this.busy = false;
    }
  }

  rates(now) {
    const samples = this.samples;
    while (samples.length > 1 && samples[1][0] <= now - 4000) samples.shift();
    const [start, before] = samples[0];
    const elapsed = (now - this.started) / 1000;
    const speed = this.paused || now - start < 250 ? 0 : (this.loaded - before) * 1000 / (now - start);
    if (now - samples.at(-1)[0] >= 200) samples.push([now, this.loaded]);
    const average = elapsed > 0 ? (this.loaded - this.base) / elapsed : 0;
    return { speed, average, elapsed };
  }

  mount = node => {
    this.node = node;
    if (!node) return;
    node.className = "tgv-transfer";
    node.dataset.direction = this.direction;
    node.innerHTML = `
      <div><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h16 M12 16V4 M6 10l6-6 6 6"/></svg>
        <bdi></bdi><strong></strong></div>
      <progress max="100"></progress>
      <div><span class="status"></span><span class="rate"></span></div>
      <div class="server"></div><p></p>
      <div><details><summary></summary><dl></dl></details>
        <button type="button" class="pause"></button><button type="button" class="action"></button></div>`;
    node.querySelector("bdi").textContent = this.name;
    node.querySelector("bdi").title = this.name;
    node.querySelector("progress").setAttribute("aria-label", this.name);
    node.querySelector(".pause").onclick = () => {
      if (this.paused) this.resume();
      else this.paused = true;
      this.render();
    };
    node.querySelector(".action").onclick = async () => {
      if (this.acting) return;
      this.acting = true;
      try {
        if (this.ended === undefined) await this.cancel?.();
        else {
          await this.retry?.();
          this.retry = null;
        }
      } catch {
        this.reason = "checkConnection";
      } finally {
        this.acting = false;
        this.render();
      }
    };
    this.render();
  };

  render() {
    const now = this.ended ?? performance.now();
    const { speed, average, elapsed } = this.rates(now);
    const el = this.node;
    if (!el) return;
    const upload = this.direction === "upload";
    const active = this.ended === undefined;
    const text = (selector, value) => {
      const field = el.querySelector(selector);
      if (field.textContent !== value) field.textContent = value;
    };
    const rate = value => value ? bytes(value) + "/s" : "—";
    const eta = speed && this.total > this.loaded ? duration(Math.ceil((this.total - this.loaded) / speed)) : "—";
    Object.assign(el.dataset, {
      state: this.state, percent: this.percent, loaded: this.loaded, total: this.total, server: this.server,
      confirmed: this.confirmed, received: this.received, sent: this.sent, browser: this.browser,
    });
    text("strong", this.percent + "%");
    el.querySelector("progress").value = active && this.total ? Math.min(99.9, this.loaded / this.total * 100) : this.percent;
    text(".status", t[this.state === "error" ? "transferError" : this.state]);
    text(".rate", [bytes(this.loaded) + " / " + bytes(this.total), active && speed ? rate(speed) : ""].filter(Boolean).join(" - "));
    const server = el.querySelector(".server");
    server.hidden = !upload;
    if (upload) {
      if (!server.firstChild) server.innerHTML = "TGVault: <span></span> - Telegram: <span></span>";
      text(".server span:first-child", this.accepted ? window.tgvText("application:uploader.uploaded") : bytes(this.server));
      text(".server span:last-child", bytes(this.confirmed));
    }
    text("p", t[this.reason] || (this.state === "delivered" ? t.checkDownload :
      this.state === "unconfirmed" ? t.inBrowser : this.state === "error" ? t.failed : ""));
    const action = el.querySelector(".action");
    action.hidden = active ? !this.cancel || this.accepted : !this.retry;
    text(".action", active ? t.cancel : t.retry);
    el.querySelector(".pause").hidden = !active || !upload || this.accepted;
    text(".pause", this.paused ? t.resumeTransfer : t.pauseTransfer);
    text("summary", t.details);
    if (el.querySelector("details").open || !active) {
      const metrics = {
        ...(upload ? {
          readBytes: bytes(this.read), serverBytes: bytes(this.server),
          queuedBytes: bytes(Math.max(0, this.server - this.confirmed)),
          sendingBytes: bytes(this.sending), confirmed: bytes(this.confirmed),
        } : {
          telegramBytes: bytes(this.received), sentBytes: bytes(this.sent),
          browserBytes: bytes(this.browser), ...(this.private ? { authenticated: bytes(this.browser) } : {}),
        }),
        ...(active ? { speed: rate(speed), remaining: eta } : {}),
        elapsed: duration(elapsed), average: rate(average),
      };
      const list = el.querySelector("dl");
      const entries = Object.entries(metrics);
      if (list.childElementCount !== entries.length * 2) {
        list.replaceChildren();
        for (const _ of entries) list.append(document.createElement("dt"), document.createElement("dd"));
      }
      entries.forEach(([label, value], i) => {
        const name = list.children[2 * i], field = list.children[2 * i + 1];
        if (name.textContent !== t[label]) name.textContent = t[label];
        if (field.textContent !== value) field.textContent = value;
      });
    }
  }
}

function updateBadge() {
  if (!badge) return;
  const count = [...history.values()].filter(row => row.ended === undefined).length;
  badge.dataset.count = count ? count.toString() : "";
  badge.dataset.percent = count ? transfers.percent() + "%" : "";
}

function tick() {
  let active = false;
  const now = performance.now();
  for (const row of history.values()) {
    if (row.ended !== undefined) continue;
    active = true;
    row.refresh(now);
    row.render();
  }
  updateBadge();
  if (!active) {
    clearInterval(timer);
    timer = null;
  }
}

function add(row, id) {
  row.id = id;
  history.set(id, row);
  timer ??= setInterval(tick, 250);
  notify();
}

export const transfers = {
  subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  snapshot: () => revision,
  count: () => history.size,
  badge(node) { badge = node; updateBadge(); },
  compare(order) {
    // Las descargas usan UUID. El identificador no indica cuándo empezaron.
    const direction = order === "reverse" ? 1 : -1;
    return (a, b) => Number(a.ended !== undefined) - Number(b.ended !== undefined)
      || direction * ((a.started ?? a.id) - (b.started ?? b.id));
  },
  rows(native, filter, mode) {
    return native.filter(item => !item.tgv && filter(item))
      .concat([...history.values()].filter(row => mode !== "ongoing" || row.ended === undefined));
  },
  percent() {
    const active = [...history.values()].filter(row => row.ended === undefined);
    const total = active.reduce((sum, row) => sum + row.total, 0);
    const loaded = active.reduce((sum, row) => sum + row.loaded, 0);
    return total ? Math.min(99, Math.floor(loaded / total * 100)) : 0;
  },
  clear(all = false) {
    for (const [id, row] of history) if (all || row.ended !== undefined) history.delete(id);
    notify();
  },
  language(locale, messages) {
    t = messages;
    number = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
    for (const row of history.values()) row.render();
  },
};

export function beginUpload(uploader, status) {
  const { task } = uploader;
  const row = new Transfer("upload", task);
  uploader.tgv = true;
  row.retry = () => uploader.retry();
  row.cancel = async () => {
    row.resume();
    await uploader.cancel();
    row.finish("cancelled");
  };
  row.poll = async () => row.uploaded(await status(task.session.session_id));
  row.nextPoll = performance.now() + 1000;
  add(row, uploader.id);
  return row;
}

export async function download(file, url, retry, request) {
  const row = new Transfer("download", file);
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = 64 | bytes[6] & 15;
  bytes[8] = 128 | bytes[8] & 63;
  const id = Array.from(bytes, (b, i) => ([4, 6, 8, 10].includes(i) ? "-" : "") + b.toString(16).padStart(2, "0")).join("");
  const source = new URL(url, location.href);
  source.searchParams.set("transfer", id);
  const worker = navigator.serviceWorker?.controller;
  row.private = source.pathname.startsWith("/private/");
  row.retry = retry;
  row.cancel = async () => {
    worker?.postMessage({ tgvCancel: id });
    try {
      await request(id, "DELETE");
      row.finish("cancelled");
    } catch {
      row.reason = "checkConnection";
    }
  };
  add(row, id);
  if (worker) {
    // El fetch del iframe puede adelantarse al mensaje que registra la descarga.
    const channel = new MessageChannel();
    await new Promise(resolve => {
      const timer = setTimeout(resolve, 3000);
      channel.port1.onmessage = () => {
        clearTimeout(timer);
        resolve();
      };
      worker.postMessage({ tgvStart: id }, [channel.port2]);
    });
    channel.port1.close();
    if (row.ended !== undefined) return;
  }
  row.poll = async () => row.downloaded(await request(id, "GET"), !!worker);
  row.nextPoll = performance.now() + 500;
  // El atributo download puede omitir el worker. Cada navegación tiene su propio
  // destino para que la siguiente no cancele una descarga que aún espera cabeceras.
  row.frame = document.createElement("iframe");
  row.frame.hidden = true;
  row.frame.src = source.href;
  document.body.append(row.frame);
}

export function workerProgress(event) {
  if (event.source !== navigator.serviceWorker.controller) return;
  const row = history.get(event.data?.tgvDownload);
  if (row && row.direction === "download") row.worker(event.data);
}
