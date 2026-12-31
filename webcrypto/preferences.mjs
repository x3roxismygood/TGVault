import { generate, unlock, transform } from "./keys.mjs";

const pref = "tgvault.v1.recipient";
const message = "Desbloquea la clave de cifrado en Ajustes → Preferencias.";
let pair,
  panel,
  active,
  channelReady = false;
function lock() {
  pair?.secretKey.fill(0);
  pair = undefined;
  render();
}
window.addEventListener("pagehide", lock);
window.addEventListener("storage", (e) => {
  if (e.key === pref) {
    active = e.newValue;
    lock();
  }
});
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
      resolve(e.data === 1);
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
    const recipient = localStorage.getItem(pref) || "";
    if (action === "active") {
      if (recipient && recipient !== pair?.id) throw Error();
      port.postMessage(recipient);
    } else if (action === "matches") {
      const match = !!pair && pair.id === context.split(".")[2];
      if (!match) warn(message);
      port.postMessage(match);
    } else {
      if (!pair || (action === "seal" && pair.id !== recipient)) throw Error();
      const result = await transform(pair, action, context, index, buffer);
      port.postMessage(result, [result]);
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
  if (method.toUpperCase() === "DELETE" && path.startsWith("/api/v4/session/")) lock();
  if (
    ["POST", "PUT"].includes(method.toUpperCase()) &&
    /^\/api\/v4\/file\/(upload|content)(\/|$)/.test(path) &&
    (!channelReady || !navigator.serviceWorker?.controller) &&
    (localStorage.getItem(pref) || path.includes("/upload/v1.") || path.endsWith("/content"))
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
  const settings = await res.json();
  active = settings.recipient;
  localStorage.setItem(pref, active);
  const sync = panel.querySelector("[name=index_sync]");
  sync.checked = settings.index_sync;
  sync.disabled = false;
  const last = settings.index_time
    ? "Última copia confirmada · " + new Date(settings.index_time * 1000).toLocaleString()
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
<p>La clave SSH Ed25519 se usa en esta pestaña. El modo privado combina ML-KEM-768 y X25519 con AES-256-GCM. Los nombres y tamaños siguen visibles.</p>
<div class="actions">
<button type="button" class="primary" data-op="choose">Abrir clave</button>
<button type="button" data-op="new">Crear clave</button>
<button type="button" class="primary" data-op="activate">Activar para nuevas subidas</button>
<button type="button" data-op="lock">Bloquear</button>
<button type="button" data-op="disable">Desactivar</button>
</div>
<form hidden autocomplete="off">
<p id="help"></p>
<input type="file" aria-label="Archivo de clave" name="key">
<input type="password" aria-label="Frase de la clave" placeholder="Frase de la clave" name="pass" autocomplete="new-password">
<input type="password" aria-label="Repetir frase" placeholder="Repetir frase" name="repeat" autocomplete="new-password">
<div class="actions"><button type="submit" class="primary">Abrir</button>
<button type="button" data-op="cancel">Cancelar</button></div>
</form>
<output aria-live="polite"></output>
</div>
<div class="box">
<label><input type="checkbox" name="index_sync" checked disabled><strong>Sincronizar la base de datos en Mensajes guardados</strong></label>
<p>Se actualiza el mismo archivo cifrado en Telegram. Desmarcar esta opción conserva la última copia.</p>
<span id="index-time" aria-live="polite"></span>
</div>
<div class="box">
<strong>Clave de recuperación</strong>
<p>Necesitarás master.key para restaurar el índice y abrir los archivos estándar. Guárdala fuera de Telegram, en un lugar seguro.</p>
<button type="button" id="download-master">Descargar master.key</button>
<form hidden id="master-key" method="post">
<p>Confirma tu contraseña web y elige una contraseña de recuperación de al menos 14 caracteres. La necesitarás para abrir esta copia.</p>
<input type="password" name="password" aria-label="Contraseña web" placeholder="Contraseña web" autocomplete="current-password" required>
<input type="password" name="recovery" aria-label="Contraseña de recuperación" placeholder="Contraseña de recuperación" autocomplete="new-password" required>
<input type="password" name="confirm" aria-label="Repetir contraseña de recuperación" placeholder="Repetir contraseña de recuperación" autocomplete="new-password" required>
<div class="actions"><button type="submit" class="primary">Confirmar descarga</button>
<button type="reset">Cancelar</button></div>
</form>
<output aria-live="polite"></output>
</div>`;

function render() {
  if (!panel?.isConnected) return;
  const ready = !!pair;
  const state = panel.querySelector("#state");
  const id = pair?.id || active;
  state.textContent =
    (active === undefined
      ? "Cargando…"
      : active
        ? "Privado · " +
          (ready ? (pair.id === active ? "desbloqueado" : "solo lectura con otra clave") : "bloqueado")
        : ready
          ? "Clave abierta · cifrado privado desactivado"
          : "Estándar · cifrado en el servidor") + (id ? " · " + id.slice(0, 12) : "");
  const show = {
    choose: !ready,
    new: !ready && !active,
    activate: ready && !active,
    lock: ready,
    disable: !!active && pair?.id === active,
    cancel: true,
  };
  for (const button of panel.querySelectorAll("[data-op]")) {
    button.hidden = !show[button.dataset.op];
    button.disabled = active === undefined || !channelReady;
  }
  const notice = panel.querySelector("output");
  const requirement = "Requiere HTTPS o localhost y un navegador con service workers. Recarga la página.";
  if (!channelReady) notice.textContent = requirement;
  else if (notice.textContent === requirement) notice.textContent = "";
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
      const body = JSON.stringify({ password: password.value, passphrase: recovery.value });
      password.value = recovery.value = confirm.value = "";
      const res = await fetch("/api/ui/privacy/master.key", {
        method: "POST",
        headers: { "X-TGV-Preference": "1", "Content-Type": "application/json" },
        body,
        cache: "no-store",
        redirect: "error",
      });
      if (res.status === 401) throw Error("Recarga Preferencias para renovar el acceso.");
      if (res.status === 403) throw Error("Comprueba la contraseña web y la dirección de TGVault.");
      if (res.status === 429) throw Error("Demasiados intentos. Espera un minuto.");
      if (!res.ok) throw Error("No se pudo descargar la clave.");
      const blob = await res.blob();
      const header = "TGVault master.key v1\n";
      if ((await blob.slice(0, header.length).text()) !== header)
        throw Error("No se recibió una copia cifrada de master.key. Actualiza TGVault.");
      download(blob, "master.key");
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
  let creating = false;
  function close() {
    form.reset();
    form.hidden = true;
  }
  node.onclick = async (e) => {
    const op = e.target.dataset.op;
    if (!op) return;
    close();
    out.textContent = "";
    try {
      if (op === "lock") lock();
      if (op === "activate" || op === "disable") {
        if (
          op === "disable" &&
          !confirm(
            "Las nuevas subidas usarán el cifrado del servidor. Conserva la clave para los archivos privados anteriores.",
          )
        )
          return;
        await policy({ recipient: op === "activate" ? pair.id : "", previous: active });
        out.textContent = active
          ? "Cifrado privado activo. Conserva una copia segura de la clave y su frase."
          : "Cifrado privado desactivado para nuevas subidas.";
      }
      if (op === "choose" || op === "new") {
        creating = op === "new";
        key.hidden = creating;
        repeat.hidden = !creating;
        form.querySelector("#help").textContent = creating
          ? "Elige una frase de al menos 14 caracteres. Guarda la clave fuera de TGVault y vuelve a abrirla para confirmar tu copia. Si pierdes la clave o la frase, no podrás recuperar los datos."
          : "Abre un archivo .tgvkey con su frase o una clave OpenSSH Ed25519 dedicada sin contraseña. No uses una clave de acceso a servidores.";
        form.querySelector("[type=submit]").textContent = creating ? "Descargar clave" : "Desbloquear";
        form.hidden = false;
        (creating ? pass : key).focus();
      }
    } catch (err) {
      out.textContent = err.message;
    }
    render();
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    try {
      if (creating) {
        if (pass.value !== repeat.value) throw Error("Las frases no coinciden.");
        const data = await generate(pass.value);
        download(
          new Blob([data], { type: "application/octet-stream" }),
          "TGVault-" + crypto.randomUUID().slice(0, 8) + ".tgvkey",
        );
        out.textContent = "Abre la clave descargada para verificarla antes de activar el cifrado.";
      } else {
        const file = key.files[0];
        if (!file || file.size > 16384) throw Error("Selecciona una clave válida.");
        const next = await unlock(await file.text(), pass.value).catch(() => null);
        if (!next) throw Error("Frase o archivo de clave incorrectos.");
        lock();
        pair = next;
        out.textContent =
          active && active !== next.id
            ? "Esta clave solo abre archivos anteriores que la usen. Para subir, bloquea y abre la clave activa."
            : active
              ? "Clave abierta hasta que bloquees o recargues la pestaña."
              : "Clave verificada. Activa el modo privado para cifrar las nuevas subidas.";
      }
      close();
    } catch (err) {
      out.textContent = err.message;
    } finally {
      pass.value = repeat.value = "";
      submit.disabled = false;
      render();
    }
  };
  render();
  try {
    await policy();
    render();
  } catch (err) {
    out.textContent = err.message;
  }
}

// The original Preferences tab contains two Platform toggle groups.
const watch = new MutationObserver(() => {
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
