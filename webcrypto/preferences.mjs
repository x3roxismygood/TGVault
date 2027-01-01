import { bytesToHex as hex } from "@noble/hashes/utils.js";
import { archiveInfo, passwordKey, passkey, recover, restore, signingKey, signFrame, answer, unlock, transform } from "./keys.mjs";

const sessionKey = document.currentScript.dataset.session;
const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("tgvault-lock") : null;
let signing, settings, timer, totp = false, epoch = 0;
async function watchSession() {
  const current = epoch;
  const { lease } = await call("lease", {});
  if (current !== epoch) throw Error("Clave bloqueada.");
  clearInterval(timer);
  timer = setInterval(async () => {
    const response = await fetch("/api/ui/privacy/alive", {
      headers: { "X-TGV-Lease": lease }, cache: "no-store",
    }).catch(() => null);
    if (response && !response.ok && epoch === current) lock();
  }, 10000);
}
const message = "Desbloquea la clave de cifrado en Ajustes → Preferencias.";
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
  if (panel && settings) enrollment(panel.querySelector("#two-factor"));
  clear(pair);
  clear(signing);
  signing = undefined;
  pair = undefined;
  render();
}
window.addEventListener("pagehide", lock);
channel?.addEventListener("message", () => { lock(); active = undefined; });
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
  channelReady = false;
  channelReady = await workerReady();
  render();
}
navigator.serviceWorker?.addEventListener("controllerchange", checkWorker);
checkWorker();
navigator.serviceWorker?.addEventListener("message", async (event) => {
  const { tgv, action, context, index, buffer } = event.data || {};
  if (tgv !== 1 || event.source !== navigator.serviceWorker.controller || !event.ports[0]) return;
  const port = event.ports[0];
  try {
    const recipient = active || "";
    if (action === "active") {
      if (recipient && recipient !== pair?.id) throw Error();
      port.postMessage(recipient ? { key: recipient, signer: signing.publicKey } : "");
    } else if (action === "matches") {
      const match = !!pair && pair.id === context.split(".")[2];
      if (!match) warn(message);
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
      action === "open" ? "No se pudo verificar el archivo. Comprueba la clave y la integridad." : message,
    );
    port.postMessage(null);
  }
});

// Avoid sending a resumed private upload if the controller was removed.
const open = XMLHttpRequest.prototype.open;
XMLHttpRequest.prototype.open = function (method, url, ...options) {
  const path = new URL(url, location.href).pathname;
  if (method.toUpperCase() === "DELETE" && path.startsWith("/api/v4/session/")) {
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
    warn("Actualiza TGVault antes de subir archivos privados.");
    throw new Error("Falta el controlador de cifrado");
  }
  return open.call(this, method, url, ...options);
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
        ? "Termina las subidas pendientes y recarga Preferencias."
        : "Recarga Preferencias para renovar el acceso.",
    );
  settings = await res.json();
  active = settings.recipient;
  sessions(panel);
  const sync = panel.querySelector("[name=index_sync]");
  sync.checked = settings.index_sync;
  sync.disabled = false;
  const last = settings.index_time
    ? "Última copia confirmada (" + modes[settings.index_mode] + "): " +
      new Date(settings.index_time * 1000).toLocaleString() +
      (settings.pending_sync ? ". Cambio pendiente de sincronizar." : "")
    : sync.checked ? "Primera copia pendiente." : "";
  panel.querySelector("#index-time").textContent = (sync.checked && settings.index_error) || last;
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
tgv-privacy button,tgv-privacy input,tgv-privacy select {min-height:44px;padding:8px 12px;font:inherit;color:inherit;background:transparent;border:1px solid var(--line);border-radius:6px;max-width:100%}
tgv-privacy select {background:Canvas;color:CanvasText}
tgv-privacy button,tgv-privacy summary {cursor:pointer}
tgv-privacy summary {min-height:44px;padding:12px 0;font-weight:bold}
tgv-privacy details.box {padding-block:4px}
tgv-privacy label:has(input:is([type=checkbox],[type=radio])) {display:flex;align-items:center;min-height:44px}
tgv-privacy button:hover {background:#199DE31a}
tgv-privacy button.primary,tgv-privacy .on button {background:#199DE3;color:#171A1F;border-color:transparent}
tgv-privacy button.primary:hover,tgv-privacy .on button:hover {background:#37A9E7}
tgv-privacy button:disabled {opacity:.55;cursor:default}
tgv-privacy [hidden],tgv-privacy[data-page]:not([data-page="standard"]) .overview,tgv-privacy[data-page]:not([data-page="standard"]) ~ * {display:none!important}
tgv-privacy output {display:block;overflow-wrap:anywhere;font-size:14px}
tgv-privacy output:not(:empty) {margin:12px 0}
tgv-privacy form {margin-top:12px}
tgv-privacy input,tgv-privacy select {margin:4px 0 12px;width:100%;box-sizing:border-box}
tgv-privacy input[type=checkbox],tgv-privacy input[type=radio] {min-height:0;width:auto;margin:0 8px 0 0;accent-color:#199DE3}
tgv-privacy #security-mode {max-width:620px}
tgv-privacy #security-mode label {display:block}
tgv-privacy #back {padding:8px 0;border:0;margin-bottom:12px}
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
<h2>Modo de seguridad</h2>
<p>Elige cómo proteger las próximas subidas y ediciones.</p>
</div>
<button id="back" hidden>← Volver a Preferencias</button>

<div class="overview">
<div class="option"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 2 4 5v6c0 5 4 9 8 11 4-2 8-6 8-11V5zM8 12l3 3 5-6"/></svg>
<div><span class="active">Activo</span><h3>Máxima</h3><p>El navegador cifra tus archivos. Necesitas tu clave para abrirlos y recuperar la base de datos.</p>
<small>Clave SSH dedicada o llave de acceso compatible.</small></div><button data-mode="maximum">Configurar</button></div>
<div class="option"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="4" y="10" width="16" height="12" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0v3M12 15v3"/></svg>
<div><span class="active">Activo</span><h3>Aumentada</h3><p>Una contraseña que tú eliges protege tus archivos y la copia de la base de datos en Telegram.</p>
<small>El navegador cifra al subir y descifra al descargar.</small></div><button data-mode="enhanced">Configurar</button></div>
<div class="option"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="4" y="10" width="16" height="12" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0M12 15v3"/></svg>
<div><span class="active">Activo</span><h3>Estándar</h3><p>Telegram y quien acceda a tu cuenta o a este servidor pueden leer tus archivos.</p>
<small>Los archivos y la copia de la base de datos se guardan sin cifrar.</small></div><button data-mode="standard">Usar Estándar</button></div>
<div class="actions"><button id="manage" hidden>Abrir clave actual</button><button id="lock" hidden>Bloquear</button></div>
</div>
<dialog aria-labelledby="heading"></dialog>
<form id="security-mode" class="box" hidden autocomplete="off" method="post">
<h2 id="heading" tabindex="-1"></h2>
<p id="help"></p>
<p id="warning" hidden></p>
<div id="manage-key" class="actions" hidden><button type="button" id="block-key">Bloquear</button><button type="button" id="replace-key">Cambiar clave</button></div>
<label id="method-label">Método
<select name="method">
<option value="ssh">Clave SSH</option>
<option value="passkey">Llave de acceso</option>
<option value="password">Contraseña de cifrado</option>
<option value="legacy">Archivo de recuperación anterior</option>
</select></label>
<p id="requirements"></p>
<label hidden id="register"><input type="checkbox" name="register">Registrar una llave de acceso nueva</label>
<label hidden id="key-label"><span>Clave privada OpenSSH Ed25519</span><input type="file" name="key"></label>
<label hidden id="pass-label"><span>Contraseña de cifrado</span><input type="password" name="pass" autocomplete="new-password"></label>
<label hidden id="repeat-label">Repite la contraseña de cifrado<input type="password" name="repeat" autocomplete="new-password"></label>
<div id="migration" hidden>
<strong>¿Qué quieres cifrar con la nueva clave?</strong>
<label><input type="radio" name="scope" value="new" checked>Solo las próximas subidas y ediciones</label>
<label><input type="radio" name="scope" value="all">También los archivos protegidos con la clave actual</label>
<p>La migración vuelve a cifrar los archivos en el navegador, incluida la papelera. Requiere espacio local y volver a subir los bloques. Mantén esta pestaña abierta.</p>
</div>
<div id="confirm-mode" hidden>
<label>Contraseña de acceso a TGVault<input type="password" name="password" autocomplete="current-password"></label>
<label>Código del autenticador o de recuperación<input type="password" name="code" autocomplete="one-time-code"></label>
</div>
<div class="actions">
<button type="button" id="cancel">Cancelar</button>
<button id="open" class="primary">Abrir clave</button>
<button id="restore" class="primary">Restaurar base de datos</button>
<button id="stage" class="primary" hidden>Preparar migración</button>
<button id="activate" class="primary">Verificar y activar</button>
</div>
<output aria-live="polite"></output>
<div id="previous" hidden><p></p><button id="old" type="button"></button></div>
</form>
<output id="result" aria-live="polite"></output>
<div class="overview">
<details class="box"><summary><strong>Cambiar contraseña</strong></summary>
<form id="change-password" method="post">
<p>Al cambiar la contraseña se cerrarán las demás sesiones.</p>
<input type="password" name="password" placeholder="Contraseña actual" autocomplete="current-password" required>
<input type="password" name="code" placeholder="Código del autenticador o de recuperación" autocomplete="one-time-code" hidden>
<input type="password" name="next" placeholder="Nueva contraseña" autocomplete="new-password" required>
<input type="password" name="repeat" placeholder="Repite la nueva contraseña" autocomplete="new-password" required>
<button value="password">Cambiar contraseña</button>
<output aria-live="polite"></output>
</form>
</details>
<details class="box"><summary><strong>Verificación en dos pasos</strong></summary>
<form id="two-factor" method="post">
<p>Al iniciar sesión se te pedirá un código de tu aplicación de autenticación.</p>
<p id="replace-notice" hidden>Los códigos anteriores dejarán de funcionar al confirmar. Introduce tu contraseña y un código nuevo de 6 dígitos de tu autenticador.</p>
<input type="password" name="password" placeholder="Contraseña actual" autocomplete="current-password" required>
<div id="enrollment" hidden>
<p>Escanea el QR con tu aplicación de autenticación e introduce el código de 6 dígitos. Tienes 5 minutos para confirmarlo.</p>
<img alt="Código QR para configurar TGVault en tu autenticador">
<details><summary>Introducir la clave manualmente</summary><code></code></details>
</div>
<input type="password" name="code" placeholder="Código del autenticador o de recuperación" autocomplete="one-time-code" hidden>
<div class="actions">
<button value="enroll">Activar verificación en dos pasos</button>
<button type="button" id="regenerate" hidden>Regenerar códigos de recuperación</button>
</div>
<output aria-live="polite"></output>
<div id="recovery">
<strong>Códigos de recuperación</strong>
<p>Guárdalos en un lugar seguro. Solo se muestran ahora y cada código sirve una vez.</p>
<output></output>
<div class="actions">
<button type="button" id="copy-codes">Copiar códigos</button>
<button type="button" id="download-codes">Descargar .txt</button>
<span role="status"></span>
</div>
</div>
</form>
</details>
<details class="box"><summary><strong>Sesiones activas</strong></summary><div id="sessions"></div>
</details>
<div class="box">
<label><input type="checkbox" name="index_sync" checked disabled><strong>Sincronizar la base de datos en Mensajes guardados</strong></label>
<p>Se actualiza el mismo mensaje en Telegram. Desmarcar esta opción conserva la última copia.</p>
<span id="index-time" aria-live="polite"></span>
</div>
</div>`;

const modes = { standard: "Estándar", inherited: "Copia anterior", enhanced: "Aumentada", maximum: "Máxima" };
const warning = "Telegram y quien acceda a tu cuenta o a este servidor pueden leer tus archivos";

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
      status.textContent = pair?.id === active ? "Desbloqueado" : "Bloqueado";
      status.className = "status";
      heading.after(status);
    }
    button.hidden = current && settings.mode === "standard";
    if (button.dataset.mode !== "standard") button.textContent = current ? "Modificar" : "Configurar";
  }
  form.hidden = !mode;
  panel.querySelector("#back").hidden = !mode || settings.restore || mode === "standard";
  if (!mode) return;
  const restore = mode === "restore", old = mode.startsWith("old-"), standard = mode === "standard";
  const enhanced = mode === "enhanced" || mode === "old-enhanced";
  const previous = form.querySelector("#previous");
  previous.hidden = old || restore || standard || !!pendingKey || !!form.dataset.replace;
  previous.querySelector("p").textContent = enhanced ?
    "Si cambiaste de contraseña, usa la anterior para abrir los archivos que protegiste con ella." :
    "Si cambiaste de clave sin migrar los archivos, usa la anterior para abrirlos.";
  previous.querySelector("button").textContent = enhanced ? "Abrir con otra contraseña" : "Abrir con otra clave";
  const needsKey = active && pair?.id !== active && !restore && !old;
  const same = mode === settings.mode;
  const manage = same && !needsKey && !form.dataset.replace;
  const activate = !manage && !needsKey && !old && !restore;
  const changing = activate && same;
  form.querySelector("#heading").textContent = restore ? "Restaurar base de datos" :
    old ? "Abrir archivos anteriores" : needsKey ? "Abre primero la clave actual" :
    standard ? "¿Usar el modo Estándar?" : "Seguridad " + modes[mode].toLowerCase();
  form.querySelector("#help").textContent = restore ? "Usa el mismo método que protegía la copia de Mensajes guardados." :
    old ? "La clave anterior solo permite leer los archivos que protegiste con ella." :
    needsKey ? "Confirma que tienes acceso a la clave activa antes de continuar." :
    manage ? "La clave está abierta en esta pestaña. Tendrás que volver a abrirla al recargar." :
    standard ? "Solo se aplica a las próximas subidas y ediciones." :
    changing ? "Conserva la clave anterior para los archivos que sigan protegidos con ella." :
    "La configuración actual se mantendrá hasta que confirmes el cambio.";
  const warningBox = form.querySelector("#warning");
  warningBox.hidden = !standard || !activate;
  warningBox.textContent = warning + ". La copia de la base de datos también se guardará sin cifrar.";
  form.querySelector("#manage-key").hidden = !manage;
  form.querySelector("#replace-key").textContent = mode === "enhanced" ? "Cambiar contraseña de cifrado" : "Cambiar clave";
  form.querySelector("#migration").hidden = !(changing && mode === "maximum");
  const migration = changing && mode === "maximum" && form.elements.scope.value === "all";
  const staged = migration && pendingKey;
  form.querySelector("#stage").hidden = !migration || !!staged;
  form.querySelector("#confirm-mode").hidden = !activate || (migration && !staged);
  if (staged) {
    form.querySelector("#migration").hidden = true;
    form.querySelector("#help").textContent = "La copia local está preparada. Confirma la migración para cambiar de clave y poner los nuevos bloques en cola.";
  }
  form.elements.code.parentElement.hidden = !settings.totp;
  form.querySelector("#activate").hidden = !activate || (migration && !staged);
  form.querySelector("#activate").textContent = standard ? "Usar Estándar" : changing ? "Confirmar cambio" : "Verificar y activar";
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
  form.querySelector("#key-label span").textContent = ssh ? "Clave privada OpenSSH Ed25519" : "Archivo de recuperación anterior";
  form.querySelector("#pass-label").hidden = !password && !legacy;
  form.querySelector("#pass-label span").textContent = password ? "Contraseña de cifrado" : "Contraseña del archivo, si tiene";
  form.querySelector("#repeat-label").hidden = !activate || !password;
  form.querySelector("#register").hidden = !activate || method !== "passkey";
  form.querySelector("#requirements").textContent = {
    password: activate ? "Elige al menos 14 caracteres. No uses la contraseña de acceso. Si la olvidas, no podrás recuperar estos datos." : "Escribe la contraseña que elegiste al activar el cifrado.",
    ssh: "Usa una clave dedicada sin contraseña. No reutilices una identidad de acceso ni publiques la clave pública.",
    passkey: "Usa una llave compatible con PRF. Para recuperar la copia necesitarás la misma llave y el mismo dominio.",
    legacy: "Selecciona el archivo de recuperación que guardaste en la versión anterior.",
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
      out.textContent = "Migrando archivo " + (file + 1) + " de " + plan.files.length +
        ": bloque " + (i + 1) + " de " + count;
      const headers = { "X-TGV-Preference": "1", "X-TGV-Migration": plan.id,
        "X-TGV-Context": token, "X-TGV-Signer": signer, "X-TGV-Block": String(i) };
      const send = async (body) => {
        if (revision !== epoch || !panel?.isConnected) throw Error("Migración interrumpida.");
        const res = await fetch("/api/ui/privacy/block", { method:"POST", headers, body,
          cache:"no-store", redirect:"error" });
        if (res.status === 401) throw Error("Abre de nuevo Preferencias y reanuda con las mismas claves.");
        if (!res.ok) throw Error("No se pudo migrar el archivo. Se mantienen los originales.");
        return res;
      };
      const frame = await (await send()).arrayBuffer();
      if (revision !== epoch) throw Error("Clave bloqueada.");
      const plain = await transform(pair, "open", old, i, frame);
      const sealed = await transform(next, "seal", token, i, plain);
      const check = await transform(next, "open", token, i, sealed);
      new Uint8Array(check).fill(0);
      if (revision !== epoch) throw Error("Clave bloqueada.");
      headers["X-TGV-Signature"] = signFrame(signing, token, i, sealed);
      await send(sealed);
    }
  }
  return plan.id;
}

async function call(action, body, binary = false) {
  const res = await fetch("/api/ui/privacy/" + action, {
    method: "POST",
    headers: { "X-TGV-Preference": "1", "Content-Type": binary ? "application/octet-stream" : "application/json" },
    body: binary ? body : JSON.stringify(body), cache: "no-store", redirect: "error",
  });
  if (!res.ok) throw Error({
    400: "Comprueba los datos y la clave seleccionada.",
    401: "Vuelve a entrar en Preferencias.",
    403: action === "regenerate" ? "Comprueba la contraseña y usa un código nuevo del autenticador." :
      "Comprueba la clave, la contraseña web y el segundo factor.",
    409: "Comprueba la copia y termina las subidas pendientes.",
    429: "Demasiados intentos. Espera un minuto.",
  }[res.status] || "No se pudo completar la operación.");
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
  if (active && current?.id !== active) throw Error("Abre la clave actual antes de cambiar.");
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
  if (revision !== epoch) throw Error("Clave bloqueada.");
  const result = await call("finish", reply);
  if (revision !== epoch) throw Error("Clave bloqueada.");
  if (pendingKey?.key === next) pendingKey = undefined;
  lock();
  if (next?.id && mode !== "standard") {
    await watchSession();
    pair = next;
    delete pair.master;
    signing = signer;
  } else clear(signer);
  if (action === "activate") channel?.postMessage("lock");
  await policy();
}

async function readKey(file, pass) {
  if (!file || file.size > 16384) throw Error("Selecciona la clave guardada.");
  const bytes = new Uint8Array(await file.arrayBuffer());
  try {
    if (new TextDecoder().decode(bytes.slice(0, 8)) === "TGVault ")
      return await recover(bytes, pass);
    if (bytes.length === 32) return { master: hex(bytes) };
    return await unlock(new TextDecoder().decode(bytes), pass);
  } catch {
    throw Error("Frase o archivo de clave incorrectos.");
  } finally {
    bytes.fill(0);
  }
}

let enrollmentTimer;
function enrollment(form, setup, regenerate = false) {
  clearTimeout(enrollmentTimer);
  const box = form.querySelector("#enrollment");
  const img = box.querySelector("img");
  const button = form.querySelector("button");
  const toggle = form.querySelector("#regenerate");
  toggle.hidden = !settings.totp;
  toggle.textContent = regenerate ? "Cancelar" : "Regenerar códigos de recuperación";
  form.querySelector("#replace-notice").hidden = !regenerate;
  box.hidden = !setup;
  box.querySelector("details").open = false;
  box.querySelector("code").textContent = setup?.secret || "";
  const code = form.elements.code;
  code.required = !!setup || settings.totp;
  code.hidden = !code.required;
  code.placeholder = setup || regenerate ? "Código del autenticador" : "Código del autenticador o de recuperación";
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
    button.textContent = "Confirmar código";
    enrollmentTimer = setTimeout(() => {
      form.reset();
      enrollment(form);
      form.querySelector("output").textContent = "El código QR ha caducado. Vuelve a iniciar la activación.";
    }, 300000);
  } else {
    img.removeAttribute("src");
    button.value = regenerate ? "regenerate" : settings.totp ? "disable" : "enroll";
    button.textContent = regenerate ? "Confirmar regeneración" :
      settings.totp ? "Desactivar verificación en dos pasos" : "Activar verificación en dos pasos";
  }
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
          throw Error("Repite la contraseña nueva de 12 a 256 caracteres.");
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
        if (action === "regenerate") out.textContent = "Códigos renovados. Los anteriores ya no funcionan.";
        form.querySelector("#recovery [role=status]").textContent = "";
        form.querySelector("#recovery output").value = result.codes.join("\n");
      } else {
        out.textContent = "Verificación en dos pasos desactivada.";
      }
      await policy();
    } catch (err) {
      out.textContent = err.message;
    } finally {
      button.disabled = false;
      if (toggle) toggle.disabled = false;
      form.elements.code.value = "";
      if (action !== "enroll") form.elements.password.value = "";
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
    row.textContent = (session.current ? "Esta sesión" : "Sesión") + ": " +
      (session.started ? new Date(session.started * 1000).toLocaleString() : "Anterior") + ". Última actividad: " +
      (session.seen ? new Date(session.seen * 1000).toLocaleString() : "desconocida") + " ";
    if (!session.current) {
      const revoke = document.createElement("button");
      revoke.type = "button";
      revoke.textContent = "Cerrar sesión";
      revoke.onclick = async () => {
        try {
          await call("revoke", { sid: session.sid });
          await policy();
        } catch (err) {
          warn(err.message);
        }
      };
      row.append(revoke);
    }
    list.append(row);
  }
}

async function mount(stack) {
  const node = document.createElement("tgv-privacy");
  panel = node;
  settings = undefined;
  node.innerHTML = markup;
  node.inert = true;
  stack.prepend(node);
  const form = node.querySelector("#security-mode"),
    out = form.querySelector("output");
  const { key, pass, repeat } = form.elements;
  const sync = node.querySelector("[name=index_sync]");
  sync.onchange = async () => {
    sync.disabled = true;
    try {
      await policy({ index_sync: sync.checked });
      render();
    } catch (err) {
      sync.checked = !sync.checked;
      sync.disabled = false;
      node.querySelector("#index-time").textContent = err.message;
    }
  };
  account(node.querySelector("#change-password"));
  account(node.querySelector("#two-factor"));
  const codes = node.querySelector("#recovery output");
  const status = node.querySelector("#recovery [role=status]");
  node.querySelector("#copy-codes").onclick = async () => {
    try {
      await navigator.clipboard.writeText(codes.value);
      status.textContent = "Códigos copiados.";
    } catch {
      window.getSelection().selectAllChildren(codes);
      status.textContent = "Copia los códigos seleccionados manualmente.";
    }
  };
  node.querySelector("#download-codes").onclick = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([codes.value], { type: "text/plain;charset=utf-8" }));
    link.download = "tgvault-codigos-de-recuperacion.txt";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  const fields = form.elements;
  const hideSecrets = () => {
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
      if (!channelReady || !window.isSecureContext) throw Error("Abre TGVault por HTTPS o en localhost y recarga.");
      if (pendingKey && op === "activate") {
        next = pendingKey.key;
      } else if (op === "activate" && mode === "standard") {
        next = null;
      } else if (method === "password") {
        if (op === "activate") {
          if (pass.value !== repeat.value) throw Error("Las contraseñas de cifrado no coinciden.");
          if (pass.value === fields.password.value) throw Error("Elige una contraseña distinta de la de acceso.");
        }
        next = await passwordKey(pass.value, op === "restore" ? archive.instance : settings.index_id);
      } else if (method === "passkey") {
        if (!window.PublicKeyCredential || !navigator.credentials)
          throw Error("Este navegador no admite llaves de acceso. Usa SSH.");
        next = await passkey((op === "activate" || op === "stage") && fields.register.checked);
      } else {
        const file = key.files[0];
        if (method === "ssh" && (!file || file.size > 16384 ||
            !(await file.text()).trim().startsWith("-----BEGIN OPENSSH PRIVATE KEY-----")))
          throw Error("Selecciona una clave privada OpenSSH Ed25519.");
        next = await readKey(file, pass.value);
        if (method === "ssh" && next.method !== "ssh") throw Error("Selecciona una clave SSH.");
      }
      if (revision !== epoch || !node.isConnected || mode !== node.dataset.page) throw Error("Operación cancelada.");
      if (op === "stage") {
        if (next.id === active) throw Error("Selecciona una clave diferente.");
        const job = await migrate(next, out);
        if (revision !== epoch || !node.isConnected || mode !== node.dataset.page)
          throw Error("Migración interrumpida.");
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
        if (!next.id) throw Error("Esta clave solo sirve para restaurar la base de datos.");
        if (next.id === active) {
          await change("unlock", settings.mode, next, form);
        } else if (mode.startsWith("old-")) {
          lock();
          await watchSession();
          pair = next;
          delete pair.master;
        } else throw Error("La clave o contraseña no corresponde al modo activo.");
        if (mode.startsWith("old-") || mode === settings.mode) cancel();
        else {
          form.reset();
          render();
        }
      } else if (op === "activate") {
        if (next?.id === active) throw Error("Ya estás usando esta clave.");
        const job = pendingKey?.job;
        await change("activate", mode, next, form, job);
        cancel();
        node.querySelector("#result").textContent = job ?
          "Migración local terminada. Espera a que se confirmen los envíos y la copia en Telegram." :
          "Cambio guardado. Se aplicará a las próximas subidas y ediciones.";
        const notice = node.querySelector("#result");
        const message = notice.textContent;
        setTimeout(() => { if (notice.textContent === message) notice.textContent = ""; }, 5500);
      }
    } catch (err) {
      out.textContent = err.name === "NotAllowedError" ? "No se pudo abrir la llave o se canceló la operación." :
        err.name === "SecurityError" ? "Usa el mismo dominio HTTPS o localhost para la llave de acceso." :
        err.name === "OperationError" ? "La clave o la contraseña no es correcta." : err.message;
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
    node.querySelector("#result").textContent = err.message;
  }
}

// The original Preferences tab contains two Platform toggle groups.
function showFactor() {
  const password = document.getElementById("password");
  if (!password || !totp || document.getElementById("tgv-code")) return;
  const code = document.createElement("input");
  code.type = "password";
  code.autocomplete = "one-time-code";
  code.placeholder = "Código del autenticador o de recuperación";
  code.id = "tgv-code";
  code.style.cssText = "width:100%;padding:16px;border:1px solid var(--line);border-radius:6px;background:transparent;color:inherit";
  password.closest(".MuiFormControl-root")?.after(code);
}

const watch = new MutationObserver(() => {
  showFactor();
  if (panel && !panel.isConnected) {
    clearTimeout(enrollmentTimer);
    discardMigration();
    archive = null;
    panel = undefined;
  }
  for (const badge of document.querySelectorAll("[data-rect-id] .MuiChip-label")) {
    const id = /^(?:Máxima|Aumentada|Privado anterior): ([a-f0-9]{8})$/.exec(badge.textContent);
    if (id) badge.dataset.tgvState = pair?.id.startsWith(id[1]) ? "Abierto" : "Bloqueado";
  }
  if (
    location.pathname !== "/settings" ||
    new URLSearchParams(location.search).get("tab") !== "preference" ||
    panel?.isConnected
  )
    return;
  const stack = document
    .querySelector('.MuiContainer-root [aria-label="Platform"]')
    ?.closest(".MuiStack-root");
  if (stack) mount(stack);
});
watch.observe(document.body, { subtree: true, childList: true });
