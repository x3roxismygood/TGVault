import { bytesToHex as hex } from "@noble/hashes/utils.js";
import { enhanced, pack, recover, restore, wrapMaster, signingKey, signFrame, answer, generate, unlock, transform } from "./keys.mjs";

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
  clearInterval(timer);
  panel?.querySelectorAll('input[type="password"],input[type="file"]').forEach((input) => { input.value = ""; });
  if (panel) panel.querySelector("#account output").textContent = "";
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
    "position:fixed;bottom:20px;left:5%;max-width:90%;z-index:2000;padding:14px 20px;background:#171A1F;color:white;border:1px solid #54B6EB;border-radius:12px";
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
      return send(field ? JSON.stringify({ ...JSON.parse(body), code: field.value.trim() }) : body);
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
    ? "Última copia confirmada · " + modes[settings.index_mode] + " · " +
      new Date(settings.index_time * 1000).toLocaleString() +
      (settings.pending_sync ? " · Cambio pendiente de sincronizar." : "")
    : sync.checked ? "Primera copia pendiente." : "";
  panel.querySelector("#index-time").textContent = (sync.checked && settings.index_error) || last;
}

function download(blob, name) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

const markup = `
<style>
tgv-privacy {display:block;max-width:700px;font:14px/1.5 Helvetica,Arial,sans-serif}
tgv-privacy select {font:inherit;padding:8px;margin:4px 8px;border-radius:8px}
tgv-privacy output {white-space:pre-wrap}
tgv-privacy strong {font-weight:600}
tgv-privacy .box {margin-top:5px;border:1px solid #8794a755;border-radius:12px;padding:14px 16px}
tgv-privacy p {margin:4px 0 10px;font-size:13px;opacity:.84}
tgv-privacy .actions {display:flex;gap:8px;align-items:center;flex-wrap:wrap}
tgv-privacy button,tgv-privacy input {padding:9px 13px;font:inherit;color:inherit;background:transparent;border:1px solid #8794a788;border-radius:10px;max-width:100%}
tgv-privacy button {cursor:pointer;font-weight:500}
tgv-privacy button:hover {background:#199DE31a}
tgv-privacy button.primary {background:#54B6EB;color:#171A1F;border-color:transparent}
tgv-privacy button.primary:hover {background:#37A9E7}
tgv-privacy button:disabled {opacity:.55;cursor:default}
tgv-privacy [hidden] {display:none!important}
tgv-privacy output {display:block;overflow-wrap:anywhere;font-size:13px}
tgv-privacy output:not(:empty) {margin-top:10px}
tgv-privacy form {margin-top:10px}
tgv-privacy input {margin-bottom:8px;width:100%;box-sizing:border-box}
tgv-privacy input[type=checkbox] {width:auto;margin:0 6px 0 0;accent-color:#199DE3}
</style>
<strong>Cifrado de archivos</strong>
<div class="box">
<b id="state"></b>
<form id="security-mode" autocomplete="off" method="post">
<label>Modo de seguridad
<select name="mode">
<option value="standard">Estándar</option>
<option value="enhanced">Aumentada</option>
<option value="maximum">Máxima</option>
</select></label>
<p id="warning" hidden>Telegram y quien acceda a tu cuenta o a este servidor pueden leer tus archivos</p>
<p id="help"></p>
<input type="file" aria-label="Archivo de clave" name="key">
<input type="password" aria-label="Frase de la clave" placeholder="Frase de la clave" name="pass" autocomplete="new-password">
<input type="password" aria-label="Repetir frase" placeholder="Repetir frase al crear una clave" name="repeat" autocomplete="new-password">
<div class="actions">
<button id="open">Abrir clave</button><button id="lock" hidden>Bloquear</button>
<button id="restore" hidden>Restaurar índice</button>
</div>
<p>Para cambiar de modo o de clave confirma tu contraseña web. Conserva las claves anteriores.</p>
<input type="password" name="password" aria-label="Contraseña para cambiar de modo" placeholder="Contraseña web" autocomplete="current-password">
<input type="password" name="code" aria-label="Segundo factor del modo" placeholder="Código de verificación, si está activado" autocomplete="one-time-code">
<div class="actions">
<button id="generate" hidden>Crear clave</button>
<button id="activate" class="primary">Verificar y activar</button>
</div>
</form>
<output aria-live="polite"></output>
</div>
<div class="box">
<form id="account" method="post">
<strong>Seguridad de la cuenta</strong>
<p>Introduce tu contraseña actual y, si usas verificación en dos pasos, un código del autenticador o de recuperación.</p>
<input type="password" name="password" placeholder="Contraseña actual" autocomplete="current-password" required>
<input type="password" name="code" placeholder="Código de verificación" autocomplete="one-time-code">
<div class="actions">
<button id="enroll" value="enroll">Activar verificación en dos pasos</button>
<button id="enable" value="enable" hidden>Confirmar código</button>
<button id="disable" value="disable" hidden>Desactivar verificación en dos pasos</button>
</div>
<output aria-live="polite"></output>
<p>Al cambiar la contraseña se cerrarán las demás sesiones.</p>
<input type="password" name="next" placeholder="Nueva contraseña" autocomplete="new-password">
<input type="password" name="repeat" placeholder="Repite la nueva contraseña" autocomplete="new-password">
<button value="password">Cambiar contraseña</button>
</form>
</div>
<div class="box">
<strong>Sesiones activas</strong><div id="sessions"></div>
</div>
<div class="box">
<label><input type="checkbox" name="index_sync" checked disabled><strong>Sincronizar la base de datos en Mensajes guardados</strong></label>
<p>Se actualiza el mismo archivo cifrado en Telegram. Desmarcar esta opción conserva la última copia.</p>
<span id="index-time" aria-live="polite"></span>
</div>
<div class="box" id="server-key" hidden>
<strong>Clave de recuperación</strong>
<p>Necesitarás master.key para restaurar el índice y abrir los archivos heredados. Guárdala fuera de Telegram, en un lugar seguro.</p>
<button type="button" id="download-master">Descargar master.key</button>
<form hidden id="master-key" method="post">
<p>Confirma tu contraseña web y elige una contraseña de recuperación de al menos 14 caracteres. La necesitarás para abrir esta copia.</p>
<input type="password" name="password" aria-label="Contraseña web" placeholder="Contraseña web" autocomplete="current-password" required>
<input type="password" name="code" aria-label="Segundo factor de la descarga" placeholder="Código de verificación, si está activado" autocomplete="one-time-code">
<input type="password" name="recovery" aria-label="Contraseña de recuperación" placeholder="Contraseña de recuperación" autocomplete="new-password" required>
<input type="password" name="confirm" aria-label="Repetir contraseña de recuperación" placeholder="Repetir contraseña de recuperación" autocomplete="new-password" required>
<div class="actions"><button type="submit" class="primary">Confirmar descarga</button>
<button type="reset">Cancelar</button></div>
</form>
<output aria-live="polite"></output>
</div>`;

const modes = { standard: "Estándar", inherited: "Heredado", enhanced: "Aumentada", maximum: "Máxima" };
const warning = "Telegram y quien acceda a tu cuenta o a este servidor pueden leer tus archivos";

function render() {
  if (!panel?.isConnected || !settings) return;
  const id = pair?.id || active;
  panel.querySelector("#state").textContent = modes[settings.mode] +
    (id ? " · " + id.slice(0, 12) + (pair ? pair.id === active ? " · Desbloqueado" : " · Solo lectura" : " · Bloqueado") : "");
  panel.querySelector("#lock").hidden = !pair;
  panel.querySelector("#server-key").hidden = !settings.export;
  panel.querySelector("#restore").hidden = !settings.restore;
  const form = panel.querySelector("#security-mode");
  const mode = form.elements.mode.value;
  form.querySelector("#warning").hidden = mode !== "standard" && settings.mode !== "standard";
  form.querySelector("#generate").hidden = mode === "standard" && settings.mode !== "maximum" && !settings.reset;
  form.querySelector("#generate").textContent = mode === "enhanced" ? "Crear archivo de recuperación" : mode === "standard" ? "Preparar nueva master.key" : "Crear .tgvkey";
  form.elements.repeat.hidden = form.querySelector("#generate").hidden;
  form.querySelector("#activate").textContent = mode === "standard" ? "Usar Estándar" : "Verificar y activar";
  form.querySelector("#help").textContent = {
    standard: "Solo afecta a las próximas escrituras.",
    enhanced: "Guarda el único archivo de recuperación y vuelve a abrirlo para activar el cifrado. Después no podrás descargarlo otra vez.",
    maximum: "Guarda y abre tu .tgvkey o usa una clave OpenSSH Ed25519 dedicada. No publiques su parte pública. Los nombres siguen visibles.",
  }[mode] + (active ? " Para cambiar, abre primero la clave actual." : "");
  if ((settings.mode === "maximum" || settings.reset) && mode === "standard")
    form.querySelector("#help").textContent += " Selecciona el archivo de recuperación anterior o prepara una nueva master.key y vuelve a abrirla.";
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
    403: "Comprueba la clave, la contraseña web y el segundo factor.",
    409: "Comprueba la copia y termina las subidas pendientes.",
    429: "Demasiados intentos. Espera un minuto.",
  }[res.status] || "No se pudo completar la operación.");
  return (binary && !body) || action === "master.key" ? new Uint8Array(await res.arrayBuffer()) : res.json();
}

function credentials(form) {
  return { password: form.elements.password.value, code: form.elements.code.value.trim() };
}

function clear(key) {
  key?.secretKey?.fill(0);
  key?.proof?.fill(0);
  if (key) delete key.master;
}

async function change(action, mode, next, form) {
  const current = action === "unlock" ? next : active ? pair : null;
  if (active && current?.id !== active) throw Error("Abre la clave actual antes de cambiar.");
  const revision = epoch;
  const signer = signingKey();
  const challenge = await call("challenge", {
    ...credentials(form), action, mode, signer: signer.publicKey,
    current: current ? hex(current.publicKey) : "",
    public: next?.publicKey ? hex(next.publicKey) : "",
    generation: next?.generation,
  });
  const reply = await answer(challenge, current, action === "unlock" ? null : next);
  if (revision !== epoch) throw Error("Clave bloqueada.");
  const result = await call("finish", reply);
  if (revision !== epoch) throw Error("Clave bloqueada.");
  if (action === "prepare") {
    clear(signer);
    return result;
  }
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

function account(node) {
  const form = node.querySelector("#account");
  const out = form.querySelector("output");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const action = e.submitter.value;
    const button = e.submitter;
    out.textContent = "";
    button.disabled = true;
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
        const state = JSON.parse(localStorage.getItem("cloudreve_session"));
        if (state?.sessions?.owner) {
          state.sessions.owner.token = result.token;
          localStorage.setItem("cloudreve_session", JSON.stringify(state));
        }
        location.reload();
        return;
      }
      if (result.secret) {
        form.querySelector("#enroll").hidden = true;
        form.querySelector("#enable").hidden = false;
        out.textContent = "Añade esta clave a tu autenticador y confirma el primer código. " + result.secret;
        return;
      }
      form.reset();
      await policy();
      out.textContent = result.codes ? "Guarda estos códigos de un solo uso. Solo se muestran ahora.\n" + result.codes.join("\n") :
        "Verificación en dos pasos desactivada.";
    } catch (err) {
      out.textContent = err.message;
    } finally {
      button.disabled = false;
      form.elements.code.value = "";
      if (action !== "enroll") form.elements.password.value = "";
    }
  };
}

function sessions(node) {
  node.querySelector("#enroll").hidden = settings.totp;
  node.querySelector("#enable").hidden = true;
  node.querySelector("#disable").hidden = !settings.totp;
  const list = node.querySelector("#sessions");
  list.replaceChildren();
  for (const session of settings.sessions) {
    const row = document.createElement("p");
    row.textContent = (session.current ? "Esta sesión" : "Sesión") + " · " +
      (session.started ? new Date(session.started * 1000).toLocaleString() : "Anterior") + " · Última actividad " +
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
  node.innerHTML = markup;
  stack.prepend(node);
  const form = node.querySelector("form"),
    out = node.querySelector("output");
  const { key, pass, repeat } = form.elements;
  const master = node.querySelector("#master-key");
  const exportKey = node.querySelector("#download-master");
  const notice = master.nextElementSibling;
  if (!window.isSecureContext) {
    exportKey.disabled = true;
    notice.textContent = "Abre TGVault por HTTPS o en localhost para descargar la clave.";
  }
  exportKey.onclick = () => {
    notice.textContent = "";
    exportKey.hidden = true;
    master.hidden = false;
    master.elements.password.focus();
  };
  master.onreset = () => {
    master.hidden = true;
    exportKey.hidden = false;
    notice.textContent = "";
  };
  master.onsubmit = async (e) => {
    e.preventDefault();
    const { password, recovery, confirm } = master.elements;
    if ([...recovery.value].length < 14) {
      notice.textContent = "Usa al menos 14 caracteres para la contraseña de recuperación.";
      recovery.focus();
      return;
    }
    if (recovery.value !== confirm.value) {
      notice.textContent = "Las contraseñas de recuperación no coinciden.";
      confirm.focus();
      return;
    }
    const buttons = master.querySelectorAll("button");
    for (const button of buttons) button.disabled = true;
    notice.textContent = "";
    try {
      // La frase de recuperación no se envía al servidor.
      const passphrase = crypto.randomUUID();
      const sealed = await call("master.key", { ...credentials(master), passphrase });
      const { master: raw } = await recover(sealed, passphrase);
      const encrypted = await wrapMaster(raw, recovery.value);
      download(new Blob([encrypted]), "master.key");
      encrypted.fill(0);
      master.reset();
      notice.textContent = "Guarda la contraseña de recuperación por separado de master.key.";
    } catch (err) {
      notice.textContent = err.message;
    } finally {
      for (const button of buttons) button.disabled = false;
    }
  };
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
  let generation;
  account(node);
  form.elements.mode.onchange = render;
  form.onsubmit = async (e) => {
    e.preventDefault();
    const op = e.submitter.id;
    const revision = epoch;
    const mode = form.elements.mode.value;
    out.textContent = "";
    const buttons = form.querySelectorAll("button");
    for (const button of buttons) button.disabled = true;
    let next;
    try {
      if (op === "lock") {
        lock();
        channel?.postMessage("lock");
        form.reset();
        return;
      }
      if (!channelReady || !window.isSecureContext) throw Error("Abre TGVault por HTTPS o en localhost y recarga.");
      if (op === "generate") {
        if (pass.value !== repeat.value || [...pass.value].length < 14) throw Error("Repite la frase de al menos 14 caracteres.");
        if (mode === "standard") {
          const pending = await change("prepare", mode, null, form);
          generation = pending.generation;
          const file = await wrapMaster(pending.master, pass.value);
          download(new Blob([file]), "master.key");
          file.fill(0);
        } else if (mode === "enhanced") {
          next = enhanced(settings.index_id);
          const pending = await change("prepare", mode, next, form);
          const file = await pack(next, pending.generation, pending.master, pass.value);
          download(new Blob([file]), "TGVault-" + next.id.slice(0, 8) + ".tgvault");
          file.fill(0);
          await policy();
        } else {
          const file = await generate(pass.value);
          download(new Blob([file]), "TGVault-" + crypto.randomUUID().slice(0, 8) + ".tgvkey");
        }
        key.value = "";
        out.textContent = "Selecciona la copia descargada, escribe su frase y pulsa Verificar y activar.";
      } else {
        if (op !== "activate" || mode !== "standard" || settings.mode === "maximum" || settings.reset)
          next = await readKey(key.files[0], pass.value);
        if (revision !== epoch) throw Error("Clave bloqueada.");
        if (op === "restore") {
          const archive = await call("restore", null, true);
          const payload = await restore(next, archive);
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
          if (!next.id) throw Error("Esta clave solo sirve para restaurar el índice.");
          if (next.id === active) await change("unlock", settings.mode, next, form);
          else {
            lock();
            await watchSession();
            pair = next;
            delete pair.master;
          }
          out.textContent = "Clave abierta hasta que bloquees o recargues la pestaña.";
        } else {
          if (mode !== "standard" && (!next.id || !!next.instance !== (mode === "enhanced")))
            throw Error("Selecciona la clave del modo elegido.");
          if (mode === "standard" && next) {
            const master = next.master;
            clear(next);
            next = { master, generation };
          }
          if (mode === "standard" && !confirm(warning + ". ¿Continuar?")) return;
          await change("activate", mode, next, form);
          generation = undefined;
          out.textContent = "Modo actualizado. Conserva las claves de tus archivos anteriores.";
        }
        key.value = "";
      }
    } catch (err) {
      out.textContent = err.message;
    } finally {
      if (next !== pair) clear(next);
      pass.value = repeat.value = form.elements.password.value = form.elements.code.value = "";
      for (const button of buttons) button.disabled = false;
      render();
    }
  };
  render();
  try {
    await policy();
    form.elements.mode.value = settings.mode === "inherited" ? (active ? "maximum" : "enhanced") : settings.mode;
    render();
  } catch (err) {
    out.textContent = err.message;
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
  code.style.cssText = "width:100%;padding:14px;border:1px solid #8794a788;border-radius:8px;background:transparent;color:inherit";
  password.closest(".MuiFormControl-root")?.after(code);
}

const watch = new MutationObserver(() => {
  showFactor();
  for (const badge of document.querySelectorAll("[data-rect-id] .MuiChip-label")) {
    const id = /^(?:Máxima|Aumentada|Privado anterior) · ([a-f0-9]{8})$/.exec(badge.textContent);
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
