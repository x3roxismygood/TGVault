import "./about.mjs";
import { integritySettings } from "./integrity.mjs";
import { catalogs } from "./catalogs.mjs";
import { upload } from "./upload.mjs";
import { beginUpload, download, transfers, workerProgress } from "./transfers.mjs";
import { bytesToHex as hex } from "@noble/hashes/utils.js";
import { archiveInfo, passwordKey, passkey, recover, restore, signingKey, signFrame, answer, unlock, transform } from "./keys.mjs";

let t, locale;
window.tgvTransfers = transfers;
window.tgvDownload = download;
window.tgvUpload = async (uploader, send, status, clear) => {
  const row = beginUpload(uploader, status);
  try {
    await upload(uploader, send, status, clear, t, row);
  } catch (error) {
    if (uploader.cancelToken.token.reason) row.finish("cancelled");
    else row.finish("error", Object.keys(t).find(key => t[key] === error.message) || "checkConnection");
    throw error;
  }
};
navigator.serviceWorker?.addEventListener("message", workerProgress);

function errorText(err) {
  if (err.name === "NotAllowedError") return t.denied;
  if (err.name === "SecurityError") return t.domain;
  if (err.name === "OperationError") return t.incorrect;
  if (err.message === "PRF") return t.unsupported;
  if (["minimum", "otherKey", "openBackup"].includes(err.message)) return t[err.message];
  return Object.values(t).includes(err.message) ? err.message : t.failed;
}

function translate(node) {
  for (const el of node.querySelectorAll("[data-label]")) el.textContent = t[el.dataset.label];
  for (const el of node.querySelectorAll("[data-placeholder]")) el.placeholder = t[el.dataset.placeholder];
  for (const el of node.querySelectorAll("[data-alt]")) el.alt = t[el.dataset.alt];
}

window.tgvLanguage = (language, messages) => {
  if (!messages) return;
  if (t && language !== locale) {
    for (const el of document.querySelectorAll("tgv-privacy output, #recovery [role=status], #tgv-warning")) {
      if (!el.textContent || el.matches("#recovery output")) continue;
      const key = Object.keys(t).find(key => t[key] === el.textContent);
      if (key) el.textContent = messages[key];
    }
  }
  locale = language;
  t = messages;
  transfers.language(language, messages);
  if (sessionStorage.getItem("tgv-relock")) {
    sessionStorage.removeItem("tgv-relock");
    warn(t.unlock);
  }
  document.querySelector('meta[name="description"]').content = t.description;
  showFactor();
  refreshBadges();
  if (!panel?.isConnected) {
    const node = document.querySelector("tgv-privacy");
    if (node) mount(node);
    return;
  }
  translate(panel);
  integritySettings(panel);
  for (const input of panel.querySelectorAll("input")) input.setCustomValidity("");
  if (!settings) return;
  const form = panel.querySelector("#two-factor");
  factorLabels(form);
  sessions(panel);
  backupStatus(panel.querySelector("[name=index_sync]"));
  catalogs(panel, t, locale, settings, readKey, switched, policy);
  render();
};

const sessionKey = document.currentScript.dataset.session;
const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("tgvault-lock") : null;
let signing, settings, timer, totp = false, epoch = 0;
async function watchSession() {
  const current = epoch;
  const { lease } = await call("lease", {});
  if (current !== epoch) throw Error(t.locked);
  clearInterval(timer);
  timer = setInterval(async () => {
    const response = await fetch("/api/ui/privacy/alive", {
      headers: { "X-TGV-Lease": lease }, cache: "no-store",
    }).catch(() => null);
    if (response && !response.ok && epoch === current) lock();
  }, 10000);
}
let pair,
  panel,
  active,
  channelReady = false;
function lock() {
  epoch++;
  discardMigration();
  clearInterval(timer);
  panel?.querySelectorAll('input[type="password"],input[type="file"]').forEach((input) => { input.value = ""; });
  panel?.querySelectorAll(".overview output").forEach((out) => { out.textContent = ""; });
  if (panel) panel.querySelector("#key-label bdi").textContent = "";
  if (panel && settings) enrollment(panel.querySelector("#two-factor"));
  clear(pair);
  clear(signing);
  signing = undefined;
  pair = undefined;
  refreshBadges();
  render();
}
window.addEventListener("pagehide", () => {
  const unlocked = !!pair;
  lock();
  if (unlocked) sessionStorage.setItem("tgv-relock", "1");
});
channel?.addEventListener("message", e => {
  lock();
  active = undefined;
  if (e.data === "catalog") location.replace("/home");
});

async function switched({ storage, session }) {
  lock();
  transfers.clear(true);
  localStorage.setItem(storage, JSON.stringify({ current: "owner", sessions: { owner: session }, anonymousSettings: {} }));
  for (let i = 0; i < 60; i++) {
    await new Promise(resolve => setTimeout(resolve, 300));
    const ping = await fetch("/api/v4/site/ping", { cache: "no-store" }).catch(() => null);
    if (ping?.ok) break;
  }
  channel?.postMessage("catalog");
  location.replace("/home");
}
function warn(text) {
  let box = document.getElementById("tgv-warning");
  if (box) box.remove();
  box = document.createElement("a");
  box.id = "tgv-warning";
  box.href = "/settings?tab=preference";
  box.setAttribute("role", "alert");
  box.style.cssText =
    "position:fixed;bottom:20px;left:5%;max-width:90%;z-index:2000;padding:12px 20px;background:#171A1F;color:white;border:1px solid #199DE3;border-radius:10px";
  box.textContent = text;
  document.body.append(box);
  setTimeout(() => box.remove(), 8000);
}

async function workerReady() {
  const worker = navigator.serviceWorker?.controller;
  if (!worker) return false;
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = setTimeout(() => resolve(false), 3000);
    channel.port1.onmessage = (e) => {
      clearTimeout(timer);
      resolve(e.data === 2);
    };
    worker.postMessage("tgv-version", [channel.port2]);
  });
}
async function checkWorker() {
  channelReady = await workerReady();
  if (!channelReady && pair) warn(t.reload);
  render();
}
navigator.serviceWorker?.addEventListener("controllerchange", checkWorker);
checkWorker();
navigator.serviceWorker?.ready.then(({ active }) => {
  if (!navigator.serviceWorker.controller) active?.postMessage("tgv-claim");
});
navigator.serviceWorker?.addEventListener("message", async (event) => {
  const { tgv, action, context, index, buffer } = event.data || {};
  if (tgv !== 1 || event.source !== navigator.serviceWorker.controller || !event.ports[0]) return;
  const port = event.ports[0];
  try {
    const recipient = active || "";
    if (action === "warning") {
      port.postMessage(context === "restart" ? t.restart : t.unlock);
    } else if (action === "active") {
      if (recipient && recipient !== pair?.id) throw Error();
      port.postMessage(recipient ? { key: recipient, signer: signing.publicKey } : "");
    } else if (action === "matches") {
      const match = !!pair && pair.id === context.split(".")[2];
      if (!match) warn(t.unlock);
      port.postMessage(match);
    } else {
      if (!pair || (action === "seal" && pair.id !== recipient)) throw Error();
      const revision = epoch;
      const result = await transform(pair, action, context, index, buffer);
      if (revision !== epoch) throw Error();
      if (action === "seal") {
        if (!signing) throw Error();
        const signature = signFrame(signing, context, index, result);
        port.postMessage({ frame: result, signer: signing.publicKey, signature }, [result]);
      } else port.postMessage(result, [result]);
    }
  } catch {
    warn(
      action === "open" ? t.integrity : t.unlock,
    );
    port.postMessage(null);
  }
});

// Avoid sending a resumed private upload if the controller was removed.
const open = XMLHttpRequest.prototype.open;
XMLHttpRequest.prototype.open = function (method, url, ...options) {
  const path = new URL(url, location.href).pathname;
  if (method.toUpperCase() === "DELETE" && path.startsWith("/api/v4/session/")) {
    transfers.clear(true);
    lock();
    channel?.postMessage("lock");
  }
  if (path === "/api/v4/user/setting/avatar") this.addEventListener("load", () => {
    if (this.status !== 200) return;
    const updated = this.responseType === "json" ? this.response : JSON.parse(this.responseText);
    if (updated.code === 0) {
      for (const avatar of document.querySelectorAll('img[src*="/api/v4/user/avatar/owner"]'))
        avatar.src = "/api/v4/user/avatar/owner?key=" + Date.now();
    }
  });
  if (path === "/api/v4/session/prepare") this.addEventListener("load", () => {
    if (this.status === 200) {
      const prepared = this.responseType === "json" ? this.response : JSON.parse(this.responseText);
      totp = !!prepared.data?.two_factor;
      showFactor();
    }
  });
  if (path === "/api/v4/session/token" && method.toUpperCase() === "POST") {
    const send = this.send.bind(this);
    this.send = (body) => {
      const field = document.getElementById("tgv-code");
      const { email, ...login } = JSON.parse(body);
      login.username = email;
      if (field) login.code = field.value.trim();
      return send(JSON.stringify(login));
    };
  }
  this.addEventListener("load", () => {
    if (this.status === 401 && pair) lock();
  });
  if (
    ["POST", "PUT"].includes(method.toUpperCase()) &&
    /^\/api\/v4\/file\/(upload|content)(\/|$)/.test(path) &&
    (!channelReady || !navigator.serviceWorker?.controller) &&
    (active !== "" || path.includes("/upload/v") || path.endsWith("/content"))
  ) {
    warn(t.reload);
    throw new Error(t.reload);
  }
  const result = open.call(this, method, url, ...options);
  if (locale && path.startsWith("/api/") && new URL(url, location.href).origin === location.origin)
    this.setRequestHeader("X-TGV-Language", locale);
  return result;
};

async function policy(changes) {
  const res = await fetch("/api/ui/privacy", {
    method: changes ? "PUT" : "GET",
    headers: { "X-TGV-Preference": "1", "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
  if (!res.ok)
    throw Error(
      res.status === 409
        ? t.finish
        : t.refresh,
    );
  settings = await res.json();
  active = settings.recipient;
  sessions(panel);
  const sync = panel.querySelector("[name=index_sync]");
  sync.checked = settings.index_sync;
  sync.disabled = false;
  backupStatus(sync);
  network(panel);
  integritySettings(panel);
  catalogs(panel, t, locale, settings, readKey, switched, policy);
}

window.tgvPlayer = () => ({
  lang: locale,
  i18n: { [locale.toLowerCase()]: t.player },
});

window.tgvPage = (type, page) => {
  if (type === "page") return t.page + " " + page;
  return { first: t.firstPage, last: t.lastPage, previous: t.prev, next: t.forward }[type];
};

window.tgvCalendar = dayjs => {
  const name = locale.toLowerCase();
  if (!dayjs.Ls[name]) {
    const month = new Intl.DateTimeFormat(locale, { month: "long" });
    const weekday = new Intl.DateTimeFormat(locale, { weekday: "long" });
    const order = new Intl.DateTimeFormat(locale, { year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(new Date()).map(({ type, value }) =>
        ({ year: "YYYY", month: "MM", day: "DD" })[type] || value).join("");
    const date = t.months ? "YYYY/MM/DD" : order;
    const region = new Intl.Locale(locale);
    const week = region.getWeekInfo?.() || region.weekInfo;
    dayjs.locale({
      name,
      months: t.months || Array.from({ length: 12 }, (_, i) => month.format(new Date(2023, i, 1))),
      weekdays: t.weekdays || Array.from({ length: 7 }, (_, i) => weekday.format(new Date(2023, 0, i + 1))),
      weekStart: (week?.firstDay ?? 1) % 7,
      formats: { L: date, LL: date, LT: "HH:mm" },
    }, null, true);
  }
  return {
    adapterLocale: name,
    localeText: {
      previousMonth: t.previousMonth, nextMonth: t.nextMonth,
      cancelButtonLabel: t.cancel, clearButtonLabel: t.clear, todayButtonLabel: t.today,
      okButtonLabel: window.tgvText("common:ok"), datePickerToolbarTitle: t.chooseDate,
      dateTimePickerToolbarTitle: t.chooseDate, timePickerToolbarTitle: t.clock.time,
      timeTableLabel: t.clock.time, openTimePickerDialogue: () => t.clock.time,
      selectViewText: view => t.clock[view] || t.clock.time,
      clockLabelText: view => t.clock[view] || t.clock.time,
      hoursClockNumberText: n => t.clock.hours + ": " + n,
      minutesClockNumberText: n => t.clock.minutes + ": " + n,
      secondsClockNumberText: n => t.clock.seconds + ": " + n,
      openDatePickerDialogue: () => t.chooseDate, dateTableLabel: t.chooseDate, fieldClearLabel: t.clear,
      calendarViewSwitchingButtonAriaLabel: view => view === "year" ? t.calendar : t.year,
      fieldYearPlaceholder: ({ digitAmount }) => t.digits[0].repeat(digitAmount),
      fieldMonthPlaceholder: () => t.digits[1].repeat(2),
      fieldDayPlaceholder: () => t.digits[2].repeat(2),
    },
  };
};

window.tgvRelativeTime = (n, unit) => {
  const relative = t?.relative;
  if (relative) {
    if (!n) return [relative.now, relative.now];
    const time = n + " " + relative[unit];
    return [relative.past.replace("{time}", time), relative.future.replace("{time}", time)];
  }
  const format = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  return [format.format(-n, unit), format.format(n, unit)];
};

function dateTime(seconds) {
  const date = new Date(seconds * 1000);
  if (Intl.DateTimeFormat.supportedLocalesOf(locale).length) return date.toLocaleString(locale);
  const two = n => String(n).padStart(2, "0");
  return [date.getFullYear(), two(date.getMonth() + 1), two(date.getDate())].join("/") +
    " " + two(date.getHours()) + ":" + two(date.getMinutes());
}

function backupStatus(sync) {
  const last = settings.index_time
    ? t.last + " (" + t[settings.index_mode] + "): " +
      dateTime(settings.index_time) +
      (settings.pending_sync ? ". " + t.pending : "")
    : sync.checked ? t.initial : "";
  const reason = settings.index_error === "offline" ? t.offline : t.conflictDB;
  panel.querySelector("#index-time").textContent = [last, sync.checked && settings.index_error ? reason : ""].filter(Boolean).join(" ");
}

const markup = `
<style>
html:has(meta[name="theme-color"][content="#20242B" i]) tgv-privacy {color-scheme:dark}
tgv-privacy {--line:light-dark(#b9bfc8,#4b5360);color-scheme:light;display:block;max-width:900px;font:14px/1.5 Helvetica,Arial,sans-serif}
tgv-privacy output {white-space:pre-wrap}
tgv-privacy strong {font-weight:bold}
tgv-privacy .box,tgv-privacy .option {margin:12px 0;border:1px solid var(--line);border-radius:10px;padding:16px}
tgv-privacy .option {display:flex;align-items:center;gap:16px}
tgv-privacy .option>div {flex:1}
tgv-privacy .option>svg {align-self:flex-start;box-sizing:content-box;padding:8px;background:light-dark(#f4f5f7,#20242b);border-radius:10px;width:24px;flex-shrink:0}
tgv-privacy h2,tgv-privacy h3 {margin:0;font:bold 20px/1.5 Helvetica,Arial,sans-serif}
tgv-privacy h3 {font-size:16px}
tgv-privacy .option.on {border:2px solid #199de3;padding:15px;background:light-dark(#f4f5f7,#20242b)}
tgv-privacy .on>svg {color:#199de3;background:#199de31f}
tgv-privacy .active {display:block;font-size:13px;font-weight:bold;color:var(--accent);margin-bottom:4px}
tgv-privacy .option:not(.on) .active {display:none}
tgv-privacy dialog {color-scheme:inherit;width:min(480px,calc(100vw - 32px));border:0;border-radius:10px;background:light-dark(#fff,#20242b);color:inherit;padding:0;box-shadow:0 12px 40px #0005}
tgv-privacy dialog::backdrop {background:#080e1980}
tgv-privacy dialog #security-mode {margin:0;padding:24px;border:0}
tgv-privacy dialog .actions {justify-content:flex-end}
tgv-privacy #previous {margin-top:24px;border-top:1px solid var(--line);padding-top:16px}
tgv-privacy #result:not(:empty) {position:fixed;bottom:24px;left:50%;translate:-50%;max-width:90vw;width:max-content;background:light-dark(#20242b,#f4f5f7);color:light-dark(#fff,#171a1f);padding:12px 16px;border-radius:10px;box-shadow:0 5px 16px #0003;z-index:1400}
@media (prefers-reduced-motion:no-preference) {
 tgv-privacy dialog[open],tgv-privacy #result:not(:empty) {animation:tgv-show .2s ease-out}
 @keyframes tgv-show {from{opacity:0;transform:translateY(12px) scale(.98)}}
}
tgv-privacy .option button {min-width:120px}
tgv-privacy .option:not(.on) button,tgv-privacy #back {color:var(--accent)}
tgv-privacy .option small {display:block;margin-top:8px;font-size:13px;color:var(--secondary)}
tgv-privacy .option p {margin:4px 0}
tgv-privacy p {margin:4px 0 12px;font-size:14px}
tgv-privacy .actions {display:flex;gap:8px;align-items:center;flex-wrap:wrap}
tgv-privacy button,tgv-privacy input,tgv-privacy textarea,tgv-privacy select {min-height:44px;padding:8px 12px;font:inherit;color:inherit;background:transparent;border:1px solid var(--line);border-radius:6px;max-width:100%}
tgv-privacy select {background:Canvas;color:CanvasText}
tgv-privacy button,tgv-privacy summary {box-sizing:border-box;cursor:pointer}
tgv-privacy summary {min-height:44px;padding:12px 0;line-height:20px;font-weight:bold}
tgv-privacy details.box {padding-block:4px}
tgv-privacy label:has(input:is([type=checkbox],[type=radio])) {display:flex;align-items:center;min-height:44px}
tgv-privacy button:hover {background:#199DE31a}
tgv-privacy button.primary,tgv-privacy .on button {background:#199DE3;color:#171A1F;border-color:transparent}
tgv-privacy button.primary:hover,tgv-privacy .on button:hover {background:#37A9E7}
tgv-privacy button:disabled {opacity:.55;cursor:default}
tgv-privacy [hidden],tgv-privacy[data-page]:not([data-page="standard"]) .overview,tgv-privacy[data-page]:not([data-page="standard"]) ~ * {display:none!important}
tgv-privacy output {display:block;overflow-wrap:anywhere;font-size:14px}
tgv-privacy output:not(:empty) {margin:12px 0}
tgv-privacy details form {margin:0 0 12px}
tgv-privacy input,tgv-privacy textarea,tgv-privacy select {margin:4px 0 12px;width:100%;box-sizing:border-box}
tgv-privacy input[type=checkbox],tgv-privacy input[type=radio] {min-height:0;width:auto;margin:0 8px 0 0;accent-color:#199DE3}
tgv-privacy #network textarea {resize:vertical;margin-bottom:4px}
tgv-privacy #network small {display:block;color:var(--secondary);font-size:13px}
tgv-privacy #network label:has(input[type=radio]) {cursor:pointer;margin-bottom:4px}
tgv-privacy #tls {max-width:620px;overflow-wrap:anywhere}
tgv-privacy #tls a {color:var(--accent)}
tgv-privacy #tls-address,tgv-privacy #network-address {white-space:pre-line;overflow-wrap:anywhere;direction:ltr}
tgv-privacy #key-label {position:relative}
tgv-privacy #key-label input {position:absolute;inset:0;height:100%;margin:0;opacity:0;cursor:pointer}
tgv-privacy #key-label:focus-within .pick {outline:2px solid var(--accent)}
tgv-privacy .pick {display:block;width:fit-content;padding:10px 12px;border:1px solid var(--line);border-radius:6px;margin-block:4px}
tgv-privacy bdi {overflow-wrap:anywhere}
tgv-privacy #security-mode {max-width:620px}
tgv-privacy #catalogs fieldset {border:0;min-width:0;margin:0;padding:0}
tgv-privacy #catalogs dialog {padding:20px;overflow-wrap:anywhere}
tgv-privacy #catalogs dialog form {margin:0}
tgv-privacy #catalogs select {text-overflow:ellipsis}
tgv-privacy #catalogs progress {width:100%}
tgv-privacy #catalogs label {display:block}
tgv-privacy #catalogs > label, tgv-privacy #remote-list {margin-top:16px}
tgv-privacy #catalogs .db-detail {overflow-wrap:anywhere;font-size:13px;margin:4px 0}
tgv-privacy #catalogs label:has(input[type=checkbox]) {display:flex}
tgv-privacy #security-mode label {display:block}
tgv-privacy #passkey-choice {margin-bottom:16px}
tgv-privacy #passkey-choice>div {position:relative;display:flex;align-items:center;gap:8px;margin-block:12px}
tgv-privacy #passkey-choice label {display:flex;flex:1;align-items:center;cursor:pointer}
tgv-privacy #passkey-choice small {display:block;color:var(--secondary);font-size:13px}
tgv-privacy #passkey-choice [role=tooltip] {position:absolute;right:0;bottom:100%;z-index:1;box-sizing:border-box;width:min(280px,100%);background:#323842;color:white;border-radius:6px;padding:8px 12px;font-size:13px}
tgv-privacy #back {margin-bottom:12px}
tgv-privacy #warning {border-left:3px solid #e39727;padding:12px 12px;background:#eb9a2212}
tgv-privacy #enrollment img {display:block;max-width:100%;margin:12px auto;image-rendering:pixelated}
tgv-privacy #enrollment details {margin-bottom:12px}
tgv-privacy #enrollment code {display:block;margin-top:8px;overflow-wrap:anywhere;user-select:all}
tgv-privacy #recovery:has(output:empty) {display:none}
tgv-privacy #recovery output {font-family:monospace;user-select:all}
@media(max-width:680px){
 tgv-privacy .option {flex-wrap:wrap;gap:12px}
 tgv-privacy .option button {width:100%}
 tgv-privacy .option>svg {padding:8px;width:20px}
 tgv-privacy .option>div {min-width:72%}
}
</style>
<div class="overview">
<h2 data-label="title"></h2>
<p data-label="intro"></p>
</div>
<button id="back" hidden data-label="back"></button>

<div class="overview">
<div class="option"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 2 4 5v6c0 5 4 9 8 11 4-2 8-6 8-11V5zM8 12l3 3 5-6"/></svg>
<div><span class="active" data-label="active"></span><h3 data-label="maximum"></h3><p data-label="maximumInfo"></p>
<small data-label="maximumKey"></small><small data-label="httpsRequired"></small></div><button data-mode="maximum" data-label="configure"></button></div>
<div class="option"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="4" y="10" width="16" height="12" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0v3M12 15v3"/></svg>
<div><span class="active" data-label="active"></span><h3 data-label="enhanced"></h3><p data-label="enhancedInfo"></p>
<small data-label="enhancedKey"></small><small data-label="httpsRequired"></small></div><button data-mode="enhanced" data-label="configure"></button></div>
<div class="option"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="4" y="10" width="16" height="12" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0M12 15v3"/></svg>
<div><span class="active" data-label="active"></span><h3 data-label="standard"></h3><p data-label="readable"></p>
<small data-label="plain"></small></div><button data-mode="standard" data-label="useStandard"></button></div>
<div class="actions"><button id="manage" hidden data-label="openCurrent"></button><button id="lock" hidden data-label="lock"></button></div>
</div>
<dialog aria-labelledby="heading"></dialog>
<form id="security-mode" class="box" hidden autocomplete="off" method="post">
<h2 id="heading" tabindex="-1"></h2>
<p id="help"></p>
<p data-label="httpsRequired" hidden></p>
<p id="warning" hidden></p>
<div id="manage-key" class="actions" hidden><button type="button" id="block-key" data-label="lock"></button><button type="button" id="replace-key" data-label="changeKey"></button></div>
<label id="method-label"><span data-label="method"></span>
<select name="method">
<option value="ssh" data-label="ssh"></option>
<option value="passkey" data-label="passkey"></option>
<option value="password" data-label="password"></option>
<option value="legacy" data-label="legacy"></option>
</select></label>
<p id="requirements"></p>
<div id="passkey-choice" hidden role="radiogroup" aria-labelledby="requirements">
<div>
<label><input type="radio" name="passkey" value="create" checked aria-labelledby="create-title" aria-describedby="create-help">
<span><strong id="create-title" data-label="createKey"></strong><small id="create-help" data-label="createHelp"></small></span></label>
<button type="button" aria-labelledby="create-title" aria-describedby="create-tip"></button>
<span id="create-tip" role="tooltip" data-label="createTip" hidden></span>
</div>
<div>
<label><input type="radio" name="passkey" value="reuse" aria-labelledby="reuse-title" aria-describedby="reuse-help">
<span><strong id="reuse-title" data-label="reuseKey"></strong><small id="reuse-help" data-label="reuseHelp"></small></span></label>
<button type="button" aria-labelledby="reuse-title" aria-describedby="reuse-tip"></button>
<span id="reuse-tip" role="tooltip" data-label="reuseTip" hidden></span>
</div>
</div>
<label hidden id="key-label"><span data-label="privateKey"></span><span class="pick" data-label="pick"></span><input type="file" name="key"><bdi></bdi></label>
<label hidden id="pass-label"><span data-label="password"></span><input type="password" name="pass" autocomplete="new-password"></label>
<label hidden id="repeat-label"><span data-label="repeat"></span><input type="password" name="repeat" autocomplete="new-password"></label>
<div id="migration" hidden>
<strong data-label="scope"></strong>
<label><input type="radio" name="scope" value="new" checked><span data-label="next"></span></label>
<label><input type="radio" name="scope" value="all"><span data-label="all"></span></label>
<p data-label="migration"></p>
</div>
<div id="confirm-mode" hidden>
<label><span data-label="loginPassword"></span><input type="password" name="password" autocomplete="current-password"></label>
<label><span data-label="code"></span><input type="password" name="code" autocomplete="one-time-code"></label>
</div>
<div class="actions">
<button type="button" id="cancel" data-label="cancel"></button>
<button id="open" class="primary" data-label="openKey"></button>
<button id="restore" class="primary" data-label="restore"></button>
<button id="stage" class="primary" hidden data-label="prepare"></button>
<button id="activate" class="primary" data-label="activate"></button>
</div>
<output aria-live="polite"></output>
<div id="previous" hidden><p></p><button id="old" type="button"></button></div>
</form>
<details id="tls" class="box" hidden>
<summary data-label="tlsTitle"></summary>
<p data-label="tlsScope"></p>
<p id="tls-locked" hidden></p>
<form method="post" hidden>
<label><input name="enabled" type="checkbox"><strong data-label="tlsEnable"></strong></label>
<p id="tls-proxy" data-label="tlsProxy"></p>
<div id="tls-setup">
<label><input type="radio" name="setup" value="auto"><span data-label="tlsAuto"></span></label>
<label><input type="radio" name="setup" value="manual"><span data-label="tlsManual"></span></label>
<p id="tls-auto" data-label="tlsTrust"></p>
<p id="tls-manual" data-label="tlsFiles"></p>
<div id="tls-current">
<button type="button" id="tls-ca" data-label="tlsDownload"></button>
<p><a target="_blank" rel="noopener"></a></p>
<p id="tls-address"></p>
</div>
<label><input type="checkbox" name="strict"><span data-label="tlsStrict"></span></label>
<p id="tls-test" data-label="tlsTest"></p>
</div>
<label><span data-label="loginPassword"></span><input type="password" name="password" autocomplete="current-password" required></label>
<label hidden><span data-label="code"></span><input type="password" name="code" autocomplete="one-time-code"></label>
<button class="primary" data-label="networkSave"></button>
<output aria-live="polite"></output>
</form>
</details>
<output id="result" aria-live="polite"></output>
<div class="overview">
<details class="box"><summary><strong data-label="changePassword"></strong></summary>
<form id="change-password" method="post">
<p data-label="logoutOthers"></p>
<input type="password" name="password" data-placeholder="current" autocomplete="current-password" required>
<input type="password" name="code" data-placeholder="code" autocomplete="one-time-code" hidden>
<input type="password" name="next" data-placeholder="newPassword" autocomplete="new-password" required>
<input type="password" name="repeat" data-placeholder="repeatPassword" autocomplete="new-password" required>
<button value="password" data-label="changePassword"></button>
<output aria-live="polite"></output>
</form>
</details>
<details class="box"><summary><strong data-label="twoFactor"></strong></summary>
<form id="two-factor" method="post">
<p data-label="factorHelp"></p>
<p id="replace-notice" hidden data-label="replaceNotice"></p>
<input type="password" name="password" data-placeholder="current" autocomplete="current-password" required>
<div id="enrollment" hidden>
<p data-label="scan"></p>
<img data-alt="qr">
<details><summary data-label="manual"></summary><code></code></details>
</div>
<input type="password" name="code" data-placeholder="code" autocomplete="one-time-code" hidden>
<div class="actions">
<button value="enroll" data-label="enable"></button>
<button type="button" id="regenerate" hidden data-label="regenerate"></button>
</div>
<output aria-live="polite"></output>
<div id="recovery">
<strong data-label="codes"></strong>
<p data-label="saveCodes"></p>
<output></output>
<div class="actions">
<button type="button" id="copy-codes" data-label="copy"></button>
<button type="button" id="download-codes" data-label="download"></button>
<span role="status"></span>
</div>
</div>
</form>
</details>
<details class="box"><summary><strong data-label="sessions"></strong></summary><div id="sessions"></div>
</details>
<details class="box"><summary data-label="networkTitle"></summary>
<p id="network-locked" hidden></p>
<form id="network" method="post" hidden>
<label><input type="radio" name="access" value="local"><span><strong data-label="onlyLocal"></strong><small data-label="onlyLocalHelp"></small></span></label>
<label><input type="radio" name="access" value="lan"><span><strong data-label="lan"></strong><small data-label="lanHelp"></small></span></label>
<label><input type="radio" name="access" value="custom"><span><strong data-label="customAccess"></strong><small data-label="customHelp"></small></span></label>
<div id="network-custom" hidden>
<label><span data-label="networkRanges"></span><textarea name="ranges" rows="3" maxlength="4096" dir="ltr" placeholder="192.168.1.20&#10;10.0.0.0/24"></textarea></label>
<button type="button" id="tailscale" data-label="addTailscale"></button>
</div>
<div id="network-notice" aria-live="polite" hidden>
<p><strong id="network-warning"></strong></p>
<div id="network-urls"><span data-label="networkOpen"></span><p id="network-address"></p></div>
<p data-label="networkFirewall"></p>
</div>
<label><span data-label="loginPassword"></span><input type="password" name="password" autocomplete="current-password" required></label>
<label hidden><span data-label="code"></span><input type="password" name="code" autocomplete="one-time-code"></label>
<button class="primary" data-label="networkSave"></button>
<output aria-live="polite"></output>
</form>
</details>
<div class="box" id="catalogs">
<h3 data-label="dbTitle"></h3>
<p class="db-detail" id="active-info"></p>
<label><strong data-label="dbName"></strong><input name="dbName" maxlength="240" autocomplete="off"></label>
<p data-label="nameHelp"></p>
<div class="actions">
<button type="button" data-operation="rename" data-label="renameDB"></button>
<button type="button" data-operation="download" data-label="downloadDB"></button>
</div>
<label><input type="checkbox" name="index_sync" checked disabled><strong data-label="sync"></strong></label>
<p data-label="syncHelp"></p>
<span id="index-time" aria-live="polite"></span>
<label><strong data-label="localCopies"></strong><select id="local-db"></select></label>
<div class="actions">
<button type="button" data-operation="switch" data-label="switchDB"></button>
<button type="button" data-operation="create" data-label="createDB"></button>
<button type="button" data-operation="search" data-label="searchDB"></button>
</div><output aria-live="polite"></output>
<div id="remote-list" hidden>
<label><strong data-label="remoteCopies"></strong><select id="remote-db"></select></label>
<p class="db-detail" id="remote-info"></p>
<div class="actions">
<button type="button" data-operation="restore" data-label="restoreCopy"></button>
<button type="button" data-operation="delete" data-label="removeDB"></button>
</div></div>
<dialog aria-labelledby="db-action"><form method="post" autocomplete="off">
<h3 id="db-action"></h3><strong></strong>
<fieldset>
<div data-for="create"><label><span data-label="dbName"></span><input name="newName" maxlength="240"></label>
<p data-label="setupStandard"></p>
<label><input type="checkbox" name="sync" checked><span data-label="sync"></span></label></div>
<div data-for="delete"><p data-label="deleteHelp"></p><p data-label="deleteRisk"></p>
<label><span data-label="confirmName"></span><input name="confirmation"></label></div>
<label><span data-label="loginPassword"></span><input type="password" name="password" required autocomplete="current-password"></label>
<label><span data-label="code"></span><input name="code" autocomplete="one-time-code"></label>
</fieldset><div class="material" hidden>
<label><span data-label="selectKey"></span><input type="file" name="file"></label>
<label><span data-label="password"></span><input type="password" name="pass" autocomplete="off"></label></div>
<progress hidden></progress><output aria-live="polite"></output>
<div class="actions"><button type="button" data-label="cancel"></button>
<button type="submit" class="primary" data-label="confirm"></button></div>
</form></dialog>
</div>
</div>`;

let archive, pendingKey;
function discardMigration() {
  clear(pendingKey?.key);
  pendingKey = undefined;
}

function render() {
  if (!panel?.isConnected || !settings) return;
  const form = panel.querySelector("#security-mode");
  const mode = panel.dataset.page;
  const dialog = panel.querySelector("dialog");
  if (mode === "standard") {
    if (!dialog.open) {
      dialog.append(form);
      form.hidden = false;
      dialog.showModal();
    }
  } else if (dialog.open) {
    dialog.close();
    dialog.after(form);
  }
  panel.querySelector("#lock").hidden = !pair;
  panel.querySelector("#manage").hidden = !active || pair?.id === active;
  for (const button of panel.querySelectorAll("[data-mode]")) {
    const current = settings.mode === button.dataset.mode && !settings.restore;
    const card = button.parentElement;
    card.classList.toggle("on", current);
    const heading = card.querySelector("h3");
    card.querySelector(".status")?.remove();
    if (current && active) {
      const status = document.createElement("small");
      status.textContent = pair?.id === active ? t.unlocked : t.locked;
      status.className = "status";
      heading.after(status);
    }
    button.hidden = current && settings.mode === "standard";
    if (button.dataset.mode !== "standard") button.textContent = current ? t.edit : t.configure;
  }
  form.hidden = !mode;
  panel.querySelector("#back").hidden = !mode || settings.restore || mode === "standard";
  if (!mode) return;
  const restore = mode === "restore", old = mode.startsWith("old-"), standard = mode === "standard";
  const enhanced = mode === "enhanced" || mode === "old-enhanced";
  const previous = form.querySelector("#previous");
  previous.hidden = old || restore || standard || !!pendingKey || !!form.dataset.replace;
  previous.querySelector("p").textContent = enhanced ?
    t.oldPasswordInfo :
    t.oldKeyInfo;
  previous.querySelector("button").textContent = enhanced ? t.oldPassword : t.oldKey;
  const needsKey = active && pair?.id !== active && !restore && !old;
  const same = mode === settings.mode;
  const manage = same && !needsKey && !form.dataset.replace;
  const activate = !manage && !needsKey && !old && !restore;
  const changing = activate && same;
  form.querySelector("#heading").textContent = restore ? t.restore :
    old ? t.oldFiles : needsKey ? t.first :
    standard ? t.confirmStandard : t[mode];
  form.querySelector("#help").textContent = restore ? t.restoreHelp :
    old ? t.oldHelp :
    needsKey ? t.prove :
    manage ? t.tab :
    standard ? t.future :
    changing ? t.keep :
    t.until;
  form.querySelector('[data-label="httpsRequired"]').hidden = mode !== "enhanced" && mode !== "maximum";
  const warningBox = form.querySelector("#warning");
  warningBox.hidden = !standard || !activate;
  warningBox.textContent = t.readable + " " + t.plain;
  form.querySelector("#manage-key").hidden = !manage;
  form.querySelector("#replace-key").textContent = mode === "enhanced" ? t.changeEncryption : t.changeKey;
  form.querySelector("#migration").hidden = !(changing && mode === "maximum");
  const migration = changing && mode === "maximum" && form.elements.scope.value === "all";
  const staged = migration && pendingKey;
  form.querySelector("#stage").hidden = !migration || !!staged;
  form.querySelector("#confirm-mode").hidden = !activate || (migration && !staged);
  if (staged) {
    form.querySelector("#migration").hidden = true;
    form.querySelector("#help").textContent = t.ready;
  }
  form.elements.code.parentElement.hidden = !settings.totp;
  form.querySelector("#activate").hidden = !activate || (migration && !staged);
  form.querySelector("#activate").textContent = standard ? t.useStandard : changing ? t.confirm : t.activate;
  form.querySelector("#open").hidden = !old && !needsKey;
  form.querySelector("#restore").hidden = !restore;
  form.querySelector("#cancel").hidden = restore || manage;
  const methods = staged ? [] : old ? (enhanced ? ["password","legacy"] : ["ssh","passkey","legacy"]) :
    restore ? (archive?.method === "ssh" ? ["ssh","legacy"] : [archive?.method || "legacy"]) :
    needsKey ? (settings.method ? [settings.method] : ["legacy","ssh"]) :
    manage || standard ? [] : mode === "enhanced" ? ["password"] : ["ssh","passkey"];
  const select = form.elements.method;
  for (const option of select.options) option.disabled = option.hidden = !methods.includes(option.value);
  if (!methods.includes(select.value)) select.value = methods[0] || "";
  const method = select.value;
  form.querySelector("#method-label").hidden = methods.length < 2;
  const ssh = method === "ssh", legacy = method === "legacy", password = method === "password";
  form.querySelector("#key-label").hidden = !ssh && !legacy;
  form.querySelector("#key-label span").textContent = ssh ? t.privateKey : t.legacy;
  form.querySelector("#pass-label").hidden = !password && !legacy;
  form.querySelector("#pass-label span").textContent = password ? t.password : t.filePassword;
  form.querySelector("#repeat-label").hidden = !activate || !password;
  form.querySelector("#passkey-choice").hidden = !activate || method !== "passkey";
  form.querySelector("#requirements").textContent = {
    password: activate ? t.choose : t.enter,
    ssh: t.sshHelp,
    passkey: t.passkeyHelp,
    legacy: t.legacyHelp,
  }[method] || "";
}

function showPage(mode, push = true) {
  if (!panel?.isConnected || location.pathname !== "/settings" || new URLSearchParams(location.search).get("tab") !== "preference") return;
  const form = panel.querySelector("#security-mode");
  discardMigration();
  form.reset();
  delete form.dataset.replace;
  form.querySelector("output").textContent = "";
  panel.querySelector("#result").textContent = "";
  if (settings.restore) mode = "restore";
  if (!["maximum","enhanced","old-enhanced","old-maximum","standard","manage","restore"].includes(mode) ||
      (mode === "restore" && !settings.restore) || (mode === "manage" && !active) ||
      (mode === "standard" && settings.mode === "standard")) mode = "";
  if (mode === "manage") mode = settings.mode;
  if (mode) panel.dataset.page = mode;
  else delete panel.dataset.page;
  tls(panel, mode);
  const url = new URL(location.href);
  if (mode && mode !== "standard") url.searchParams.set("security", mode);
  else url.searchParams.delete("security");
  if (url.href !== location.href) {
    if (push) history.pushState(history.state, "", url);
    else history.replaceState(history.state, "", url);
  }
  render();
  if (mode) {
    form.querySelector("#heading").focus({preventScroll:true});
    if (mode !== "standard") panel.scrollIntoView({block:"start"});
  }
}

window.addEventListener("popstate", () => {
  const url = new URL(location.href);
  if (panel?.isConnected && settings && url.pathname === "/settings" && url.searchParams.get("tab") === "preference")
    showPage(url.searchParams.get("security"), false);
});

async function migrate(next, out) {
  const revision = epoch;
  const signer = signing.publicKey;
  const plan = await call("migrate", { signer, target: next.id });
  const block = 32 * 1024 ** 2;
  for (const [file, { old, next: token, done }] of plan.files.entries()) {
    const count = Math.max(1, Math.ceil(Number(old.split(".")[1]) / block));
    for (let i = done; i < count; i++) {
      out.textContent = t.progress.replace("{file}", file + 1).replace("{files}", plan.files.length)
        .replace("{block}", i + 1).replace("{blocks}", count);
      const headers = { "X-TGV-Preference": "1", "X-TGV-Migration": plan.id,
        "X-TGV-Context": token, "X-TGV-Signer": signer, "X-TGV-Block": String(i) };
      const send = async (body) => {
        if (revision !== epoch || !panel?.isConnected) throw Error(t.interrupted);
        const res = await fetch("/api/ui/privacy/block", { method:"POST", headers, body,
          cache:"no-store", redirect:"error" });
        if (res.status === 401) throw Error(t.resume);
        if (!res.ok && !(body && res.status === 503 && res.headers.has("Retry-After"))) throw Error(t.failedMigration);
        return res;
      };
      const frame = await (await send()).arrayBuffer();
      if (revision !== epoch) throw Error(t.locked);
      const plain = await transform(pair, "open", old, i, frame);
      const sealed = await transform(next, "seal", token, i, plain);
      const check = await transform(next, "open", token, i, sealed);
      new Uint8Array(check).fill(0);
      if (revision !== epoch) throw Error(t.locked);
      headers["X-TGV-Signature"] = signFrame(signing, token, i, sealed);
      while ((await send(sealed)).status === 503)
        await new Promise(resolve => setTimeout(resolve, 5000));
    }
  }
  return plan.id;
}

async function call(action, body, binary = false) {
  const res = await fetch("/api/ui/privacy/" + action, {
    method: "POST",
    headers: { "X-TGV-Preference": "1", "X-TGV-Language": locale, "Content-Type": binary ? "application/octet-stream" : "application/json" },
    body: binary ? body : JSON.stringify(body), cache: "no-store", redirect: "error",
  });
  if ((action === "network" || action === "tls") && res.status === 409)
    throw Error(await res.text());
  if (action === "tls" && res.status === 400) throw Error(t.tlsInvalid);
  if (!res.ok) throw Error({
    400: action === "network" ? t.invalidRange : t.checkKey,
    401: t.refresh,
    403: action === "regenerate" ? t.checkCode :
      t.checkAccess,
    409: t.checkBackup,
    429: t.limit,
  }[res.status] || t.failed);
  return binary && !body ? new Uint8Array(await res.arrayBuffer()) : res.json();
}

function credentials(form) {
  return { password: form.elements.password.value, code: form.elements.code.value.trim() };
}

function clear(key) {
  key?.secretKey?.fill(0);
  key?.proof?.fill(0);
  key?.blockKey?.fill(0);
  if (key) delete key.master;
}

async function change(action, mode, next, form, migration) {
  const current = action === "unlock" ? next : active ? pair : null;
  if (active && current?.id !== active) throw Error(t.first);
  const revision = epoch;
  const signer = signingKey();
  const challenge = await call("challenge", {
    ...credentials(form), action, mode, signer: signer.publicKey,
    current: current ? hex(current.publicKey) : "",
    public: next?.publicKey ? hex(next.publicKey) : "",
    method: action === "unlock" ? settings.method : next?.method || "",
    instance: next?.instance,
    migration,
  });
  const reply = await answer(challenge, current, action === "unlock" ? null : next);
  if (revision !== epoch) throw Error(t.locked);
  const result = await call("finish", reply);
  if (revision !== epoch) throw Error(t.locked);
  if (pendingKey?.key === next) pendingKey = undefined;
  lock();
  if (next?.id && mode !== "standard") {
    await watchSession();
    pair = next;
    delete pair.master;
    signing = signer;
    refreshBadges();
  } else clear(signer);
  if (action === "activate") channel?.postMessage("lock");
  await policy();
}

async function readKey(file, pass) {
  if (!file || file.size > 16384) throw Error(t.selectKey);
  const bytes = new Uint8Array(await file.arrayBuffer());
  try {
    if (new TextDecoder().decode(bytes.slice(0, 8)) === "TGVault ")
      return await recover(bytes, pass);
    if (bytes.length === 32) return { master: hex(bytes) };
    return await unlock(new TextDecoder().decode(bytes), pass);
  } catch {
    throw Error(t.wrongFile);
  } finally {
    bytes.fill(0);
  }
}

function factorLabels(form) {
  const button = form.querySelector("button");
  const action = button.value;
  button.textContent = { enable: t.confirmCode, disable: t.disable, enroll: t.enable, regenerate: t.confirmCodes }[action];
  form.querySelector("#regenerate").textContent = action === "regenerate" ? t.cancel : t.regenerate;
  form.elements.code.placeholder = action === "enable" || action === "regenerate" ? t.authCode : t.code;
}

let enrollmentTimer;
function enrollment(form, setup, regenerate = false) {
  clearTimeout(enrollmentTimer);
  const box = form.querySelector("#enrollment");
  const img = box.querySelector("img");
  const button = form.querySelector("button");
  const toggle = form.querySelector("#regenerate");
  toggle.hidden = !settings.totp;
  form.querySelector("#replace-notice").hidden = !regenerate;
  box.hidden = !setup;
  box.querySelector("details").open = false;
  box.querySelector("code").textContent = setup?.secret || "";
  const code = form.elements.code;
  code.required = !!setup || settings.totp;
  code.hidden = !code.required;
  if (setup || regenerate) {
    code.pattern = "[0-9]{6}";
    code.inputMode = "numeric";
  } else {
    code.removeAttribute("pattern");
    code.removeAttribute("inputmode");
  }
  if (setup) {
    img.src = "data:image/png;base64," + setup.qr;
    button.value = "enable";
    enrollmentTimer = setTimeout(() => {
      form.reset();
      enrollment(form);
      form.querySelector("output").textContent = t.expired;
    }, 300000);
  } else {
    img.removeAttribute("src");
    button.value = regenerate ? "regenerate" : settings.totp ? "disable" : "enroll";
  }
  factorLabels(form);
}

function account(form) {
  const out = form.querySelector("output");
  const toggle = form.querySelector("#regenerate");
  if (toggle) toggle.onclick = () => {
    const regenerate = form.querySelector("button").value !== "regenerate";
    form.elements.password.value = "";
    form.elements.code.value = "";
    out.textContent = "";
    enrollment(form, null, regenerate);
    if (regenerate) form.elements.password.focus();
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const action = e.submitter.value;
    const button = e.submitter;
    out.textContent = "";
    button.disabled = true;
    if (toggle) toggle.disabled = true;
    try {
      const body = credentials(form);
      if (action === "password") {
        if (form.elements.next.value !== form.elements.repeat.value || form.elements.next.value.length < 12)
          throw Error(t.repeatLogin);
        body.new_password = form.elements.next.value;
      }
      const result = await call(action, body);
      if (action === "password") {
        lock();
        channel?.postMessage("lock");
        const state = JSON.parse(localStorage.getItem(sessionKey));
        if (state?.sessions?.owner) {
          state.sessions.owner.token = result.token;
          localStorage.setItem(sessionKey, JSON.stringify(state));
        }
        location.reload();
        return;
      }
      if (result.secret) {
        enrollment(form, result);
        return;
      }
      form.reset();
      enrollment(form);
      if (result.codes) {
        if (action === "regenerate") out.textContent = t.renewed;
        form.querySelector("#recovery [role=status]").textContent = "";
        form.querySelector("#recovery output").value = result.codes.join("\n");
      } else {
        out.textContent = t.disabled;
      }
      await policy();
    } catch (err) {
      out.textContent = errorText(err);
    } finally {
      button.disabled = false;
      if (toggle) toggle.disabled = false;
      form.elements.code.value = "";
      if (action !== "enroll") form.elements.password.value = "";
    }
  };
}

function tls(node, mode) {
  const box = node.querySelector("#tls");
  const form = box.querySelector("form");
  const out = form.querySelector("output");
  const config = settings.network;
  form.reset();
  out.textContent = "";
  box.hidden = !["enhanced", "maximum"].includes(mode);
  if (box.hidden) {
    box.open = false;
    return;
  }
  const locked = box.querySelector("#tls-locked");
  locked.hidden = !config.locked;
  form.hidden = !!config.locked;
  if (config.locked) {
    locked.dataset.label = config.locked;
    locked.textContent = t[config.locked];
    return;
  }
  const { enabled, setup, strict, code, password } = form.elements;
  enabled.checked = !!config.tls;
  setup.value = config.tls || "auto";
  strict.checked = config.strict.includes(mode);
  code.parentElement.hidden = !settings.totp;
  code.required = settings.totp;
  const link = form.querySelector("a");
  link.textContent = config.localUrl;
  link.href = config.localUrl + "/settings?tab=preference&security=" + mode;
  form.querySelector("#tls-address").textContent = config.mode === "local" ? "" : config.secureUrls.join("\n");
  const download = form.querySelector("#tls-ca");
  download.hidden = config.tls !== "auto";
  download.onclick = async () => {
    const response = await fetch("/api/ui/privacy/ca", { headers: { "X-TGV-Preference": "1" } });
    if (!response.ok) {
      out.textContent = t.refresh;
      return;
    }
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await response.blob());
    a.download = "TGVault-CA.crt";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  function update() {
    form.querySelector("#tls-proxy").hidden = enabled.checked;
    form.querySelector("#tls-setup").hidden = !enabled.checked;
    form.querySelector("#tls-manual").hidden = setup.value !== "manual";
    form.querySelector("#tls-auto").hidden = setup.value !== "auto";
    const ready = config.ready && setup.value === config.tls;
    form.querySelector("#tls-current").hidden = !ready;
    strict.disabled = !ready || location.protocol !== "https:";
    form.querySelector("#tls-test").hidden = !strict.disabled;
  }
  form.onchange = update;
  update();
  if (config.tls && !config.ready) out.textContent = t.tlsInvalid;
  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector(".primary");
    button.disabled = true;
    try {
      settings.network = await call("tls", {
        ...credentials(form), mode, setup: enabled.checked ? setup.value : "",
        local: enabled.checked && strict.checked,
      });
      network(node);
      tls(node, node.dataset.page);
      out.textContent = t.networkSaved;
    } catch (err) {
      out.textContent = errorText(err);
    } finally {
      password.value = code.value = "";
      button.disabled = false;
    }
  };
}

function network(node) {
  const form = node.querySelector("#network");
  const notice = node.querySelector("#network-locked");
  const config = settings.network;
  form.hidden = !!config.locked;
  notice.hidden = !config.locked;
  if (config.locked) {
    notice.dataset.label = config.locked;
    notice.textContent = t[config.locked];
    return;
  }
  const { access, ranges, password, code } = form.elements;
  const out = form.querySelector("output");
  const add = form.querySelector("#tailscale");
  const tailscale = "100.64.0.0/10";
  access.value = config.mode;
  ranges.value = config.ranges;
  code.parentElement.hidden = !settings.totp;
  code.required = settings.totp;
  function update() {
    const custom = access.value === "custom";
    form.querySelector("#network-custom").hidden = !custom;
    ranges.required = custom;
    add.disabled = ranges.value.split("\n").some(line => line.trim() === tailscale);
    form.querySelector("#network-notice").hidden = access.value === "local";
    const secure = settings.mode !== "standard" || settings.recipient;
    const warning = form.querySelector("#network-warning");
    warning.dataset.label = secure ? "networkHttps" : "networkHttp";
    warning.textContent = t[warning.dataset.label];
    const urls = secure ? config.secureUrls :
      custom ? [...config.tailscale, ...config.urls] : config.urls;
    form.querySelector("#network-urls").hidden = !urls.length;
    form.querySelector("#network-address").textContent = urls.join("\n");
    out.textContent = "";
  }
  update();
  form.oninput = update;
  add.onclick = () => {
    ranges.value = [ranges.value.trim(), tailscale].filter(Boolean).join("\n");
    update();
  };
  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector(".primary");
    button.disabled = true;
    try {
      settings.network = await call("network", {
        ...credentials(form), mode: access.value, ranges: ranges.value.trim(),
      });
      network(node);
      out.textContent = t.networkSaved;
    } catch (err) {
      out.textContent = errorText(err);
    } finally {
      password.value = code.value = "";
      button.disabled = false;
    }
  };
}

function sessions(node) {
  const form = node.querySelector("#two-factor");
  const action = form.querySelector("button").value;
  if (settings.totp ? action !== "regenerate" : action !== "enable") enrollment(form);
  const code = node.querySelector("#change-password [name=code]");
  code.required = settings.totp;
  code.hidden = !settings.totp;
  const list = node.querySelector("#sessions");
  list.replaceChildren();
  for (const session of settings.sessions) {
    const row = document.createElement("p");
    row.textContent = (session.current ? t.thisSession : t.session) + ": " +
      (session.started ? dateTime(session.started) : t.previous) + ". " + t.seen + ": " +
      (session.seen ? dateTime(session.seen) : t.unknown) + " ";
    if (!session.current) {
      const revoke = document.createElement("button");
      revoke.type = "button";
      revoke.textContent = t.logout;
      revoke.onclick = async () => {
        try {
          await call("revoke", { sid: session.sid });
          await policy();
        } catch (err) {
          warn(errorText(err));
        }
      };
      row.append(revoke);
    }
    list.append(row);
  }
}

async function mount(node) {
  panel = node;
  settings = undefined;
  node.innerHTML = markup;
  translate(node);
  node.addEventListener("invalid", e => e.target.setCustomValidity(
    e.target.validity.patternMismatch ? t.sixDigits : t.required
  ), true);
  node.addEventListener("input", e => e.target.setCustomValidity?.(""));
  node.inert = true;
  const form = node.querySelector("#security-mode"),
    out = form.querySelector("output");
  const { key, pass, repeat } = form.elements;
  const filename = key.nextElementSibling;
  key.onchange = () => { filename.textContent = key.files[0]?.name || ""; };
  form.onreset = () => { filename.textContent = ""; };
  const sync = node.querySelector("[name=index_sync]");
  sync.onchange = async () => {
    sync.disabled = true;
    try {
      await policy({ index_sync: sync.checked });
      render();
    } catch (err) {
      sync.checked = !sync.checked;
      sync.disabled = false;
      node.querySelector("#index-time").textContent = errorText(err);
    }
  };
  account(node.querySelector("#change-password"));
  account(node.querySelector("#two-factor"));
  const codes = node.querySelector("#recovery output");
  const status = node.querySelector("#recovery [role=status]");
  node.querySelector("#copy-codes").onclick = async () => {
    try {
      await navigator.clipboard.writeText(codes.value);
      status.textContent = t.copied;
    } catch {
      window.getSelection().selectAllChildren(codes);
      status.textContent = t.copyManually;
    }
  };
  node.querySelector("#download-codes").onclick = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([codes.value], { type: "text/plain;charset=utf-8" }));
    link.download = "TGVault-" + t.codes + ".txt";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  const fields = form.elements;
  const hideSecrets = () => {
    filename.textContent = "";
    for (const input of form.querySelectorAll('input[type="password"],input[type="file"]')) input.value = "";
  };
  const cancel = () => showPage("", false);
  node.querySelector("dialog").oncancel = (event) => {
    event.preventDefault();
    if (!form.querySelector("#cancel").disabled) cancel();
  };
  node.querySelector("#cancel").onclick = node.querySelector("#back").onclick = cancel;
  node.querySelector("#manage").onclick = () => showPage("manage");
  node.querySelector("#old").onclick = () => showPage("old-" + node.dataset.page);
  for (const button of node.querySelectorAll("[data-mode]"))
    button.onclick = () => showPage(button.dataset.mode);
  node.querySelector("#replace-key").onclick = () => {
    form.reset();
    form.dataset.replace = "1";
    render();
  };
  node.querySelector("#block-key").onclick = node.querySelector("#lock").onclick = () => {
    lock();
    channel?.postMessage("lock");
    cancel();
  };
  for (const option of fields.scope) option.onchange = render;
  for (const button of form.querySelectorAll("#passkey-choice button")) {
    const tip = button.nextElementSibling;
    button.onpointerenter = button.onfocus = () => {
      for (const other of form.querySelectorAll("[role=tooltip]")) other.hidden = other !== tip;
    };
    button.onpointerleave = button.onblur = () => { tip.hidden = true; };
    button.onclick = () => { button.focus(); tip.hidden = false; };
    button.onkeydown = e => { if (e.key === "Escape") tip.hidden = true; };
  }
  fields.method.onchange = () => { hideSecrets(); render(); };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const op = e.submitter?.id;
    if (!op || e.submitter.hidden) return;
    const revision = epoch;
    const mode = node.dataset.page;
    const method = fields.method.value;
    out.textContent = "";
    const buttons = node.querySelectorAll("button");
    for (const input of form.querySelectorAll("input,select")) input.disabled = true;
    for (const button of buttons) button.disabled = true;
    let next;
    try {
      if (!channelReady || !window.isSecureContext) throw Error(t.https);
      if (pendingKey && op === "activate") {
        next = pendingKey.key;
      } else if (op === "activate" && mode === "standard") {
        next = null;
      } else if (method === "password") {
        if (op === "activate") {
          if (pass.value !== repeat.value) throw Error(t.mismatch);
          if (pass.value === fields.password.value) throw Error(t.distinct);
        }
        next = await passwordKey(pass.value, op === "restore" ? archive.instance : settings.index_id);
      } else if (method === "passkey") {
        if (!window.PublicKeyCredential || !navigator.credentials)
          throw Error(t.unsupported);
        next = await passkey((op === "activate" || op === "stage") && fields.passkey.value === "create");
      } else {
        const file = key.files[0];
        if (method === "ssh" && (!file || file.size > 16384 ||
            !(await file.text()).trim().startsWith("-----BEGIN OPENSSH PRIVATE KEY-----")))
          throw Error(t.selectSSH);
        next = await readKey(file, pass.value);
        if (method === "ssh" && next.method !== "ssh") throw Error(t.selectSSH);
      }
      if (revision !== epoch || !node.isConnected || mode !== node.dataset.page) throw Error(t.cancelled);
      if (op === "stage") {
        if (next.id === active) throw Error(t.different);
        const job = await migrate(next, out);
        if (revision !== epoch || !node.isConnected || mode !== node.dataset.page)
          throw Error(t.interrupted);
        pendingKey = { key: next, job };
        out.textContent = "";
        return;
      }
      if (op === "restore") {
        const payload = await restore(next, archive.bytes);
        try {
          await call("restore", payload, true);
        } finally {
          payload.fill(0);
        }
        channel?.postMessage("lock");
        location.reload();
        return;
      }
      if (op === "open") {
        if (!next.id) throw Error(t.restoreOnly);
        if (next.id === active) {
          await change("unlock", settings.mode, next, form);
        } else if (mode.startsWith("old-")) {
          lock();
          await watchSession();
          pair = next;
          delete pair.master;
          refreshBadges();
        } else throw Error(t.wrongMode);
        document.getElementById("tgv-warning")?.remove();
        if (mode.startsWith("old-") || mode === settings.mode) cancel();
        else {
          form.reset();
          render();
        }
      } else if (op === "activate") {
        if (next?.id === active) throw Error(t.same);
        const job = pendingKey?.job;
        await change("activate", mode, next, form, job);
        cancel();
        node.querySelector("#result").textContent = job ? t.migrated : t.saved;
        const notice = node.querySelector("#result");
        const message = notice.textContent;
        setTimeout(() => { if (notice.textContent === message) notice.textContent = ""; }, 5500);
      }
    } catch (err) {
      out.textContent = errorText(err);
    } finally {
      if (next !== pair && next !== pendingKey?.key) clear(next);
      hideSecrets();
      for (const button of buttons) button.disabled = false;
      for (const input of form.querySelectorAll("input,select")) input.disabled = false;
      render();
    }
  };
  try {
    await policy();
    archive = null;
    if (settings.restore) {
      const bytes = await call("restore", null, true);
      archive = { bytes, ...archiveInfo(bytes) };
    }
    node.inert = false;
    if (node === panel) showPage(new URL(location.href).searchParams.get("security"), false);
  } catch (err) {
    node.querySelector("#result").textContent = errorText(err);
  }
}

function showFactor() {
  const slot = document.querySelector("tgv-otp");
  if (!slot || !t) return;
  if (!totp) return slot.replaceChildren();
  const code = slot.querySelector("input") || document.createElement("input");
  code.type = "password";
  code.autocomplete = "one-time-code";
  code.placeholder = t.code;
  code.setAttribute("aria-label", t.code);
  code.id = "tgv-code";
  if (!code.isConnected) slot.append(code);
}

customElements.define("tgv-otp", class extends HTMLElement {
  connectedCallback() { showFactor(); }
});

customElements.define("tgv-privacy", class extends HTMLElement {
  connectedCallback() {
    if (t && panel !== this) mount(this);
  }
  disconnectedCallback() {
    if (panel !== this) return;
    clearTimeout(enrollmentTimer);
    discardMigration();
    archive = null;
    panel = undefined;
  }
});

window.tgvBadge = badge => {
  if (!badge?.dataset.tgvKey || !t) return;
  const label = badge.querySelector(".MuiChip-label");
  if (label) label.dataset.tgvState = pair?.id === badge.dataset.tgvKey ? t.opened : t.locked;
};

function refreshBadges() {
  for (const badge of document.querySelectorAll("[data-tgv-key]")) window.tgvBadge(badge);
}
