import { archiveInfo, passkey, passwordKey, restore } from "./keys.mjs";

const endpoint = "/api/ui/privacy/catalogs";
const headers = { "X-TGV-Preference": "1" };

async function request(t, data) {
  const binary = data instanceof Uint8Array;
  const response = await fetch(endpoint, {
    method: data ? "POST" : "GET",
    headers: { ...headers, "Content-Type": binary ? "application/octet-stream" : "application/json" },
    cache: "no-store",
    body: binary ? data : JSON.stringify(data),
  });
  if (!response.ok) {
    const reason = await response.text();
    if (["duplicateName", "databaseBusy"].includes(reason)) throw Error(t[reason]);
    throw Error(({401:t.refresh, 403:t.checkCode, 409:t.conflictDB, 429:t.limit, 503:t.offline})[response.status] || t.failed);
  }
  if (data?.action === "download") return response;
  if (response.headers.get("Content-Type") === "application/octet-stream")
    return new Uint8Array(await response.arrayBuffer());
  return response.json();
}

function option(m, locale, t) {
  const date = m.time ? new Date(m.time * 1000).toLocaleString(locale) : "";
  const size = m.size ? new Intl.NumberFormat(locale, { style: "unit", unit: "byte" }).format(m.size) : "";
  return new Option([m.name, t[m.mode], date, size, m.id.slice(0,8)].filter(Boolean).join(" - "), m.id);
}

export async function catalogs(panel, t, locale, settings, readKey, switched, reload) {
  const box = panel.querySelector("#catalogs");
  const dialog = box.querySelector("dialog");
  const form = dialog.querySelector("form");
  const local = box.querySelector("#local-db");
  const remote = box.querySelector("#remote-db");
  const status = box.querySelector("output");
  const message = form.querySelector("output");
  const progress = form.querySelector("progress");
  const name = box.querySelector("[name=dbName]");
  const fields = form.elements;
  const buttons = box.querySelectorAll("[data-operation]");
  let list = [], selected, archive, info, task;

  function update() {
    box.querySelector("#remote-info").textContent = selected ? remote.selectedOptions[0].text : "";
    for (const button of buttons) {
      switch (button.dataset.operation) {
        case "switch": button.disabled = !local.value || local.value === info.active; break;
        case "restore": button.disabled = !selected || info.local.some(m=>m.id === selected.id); break;
        case "delete": button.disabled = !selected || selected.id === info.active; break;
        case "rename": button.disabled = !name.value.trim() || name.value.trim() === info.name; break;
        default: button.disabled = false;
      }
    }
  }

  async function refresh() {
    info = await request(t);
    name.value = info.name;
    local.replaceChildren(...info.local.map(m=>option(m,locale,t)));
    if (!local.options.length) local.add(new Option(info.name, ""));
    local.value = info.active || "";
    box.querySelector("#active-info").textContent = t.active + ": " + (local.selectedOptions[0]?.text || info.name);
    update();
  }

  async function search() {
    status.textContent = t.loading;
    selected = null;
    remote.replaceChildren();
    box.querySelector("#remote-list").hidden = true;
    update();
    list = await request(t, {action:"search"});
    status.textContent = list.length ? "" : t.noRemote;
    remote.add(new Option(t.selectDB, ""));
    for (const m of list) remote.add(option(m, locale, t));
    box.querySelector("#remote-list").hidden = !list.length;
    update();
  }

  function confirm(action, title) {
    task = action;
    archive = null;
    form.reset();
    progress.hidden = true;
    message.textContent = "";
    form.querySelector("h3").textContent = title;
    form.querySelector("strong").textContent = action === "switch" ? local.selectedOptions[0].text
      : action === "rename" ? name.value : action === "create" ? "" : selected?.name || info.name;
    for (const node of form.querySelectorAll("[data-for]")) node.hidden = node.dataset.for !== task;
    form.querySelector("fieldset").hidden = false;
    form.querySelector("fieldset").disabled = false;
    fields.confirmation.required = action === "delete";
    fields.file.value = fields.pass.value = "";
    fields.newName.required = action === "create";
    fields.code.required = settings.totp;
    fields.code.closest("label").hidden = !settings.totp;
    form.querySelector(".material").hidden = true;
    dialog.showModal();
  }

  const fail = err => {
    const out = dialog.open ? message : status;
    out.textContent = Object.values(t).includes(err.message) ? err.message : t[err.message] || t.failed;
  };
  name.oninput = local.onchange = update;
  remote.onchange = () => { selected = list[remote.selectedIndex - 1]; update(); };
  for (const button of buttons) {
    button.disabled = true;
    button.onclick = () => {
      const action = button.dataset.operation;
      if (action === "search") search().catch(fail);
      else confirm(action, button.textContent);
    };
  }
  dialog.onclose = () => { form.reset(); archive = null; };
  form.querySelector("[type=button]").onclick = () => dialog.close();
  form.onsubmit = async e => {
    e.preventDefault();
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    message.textContent = t.loading;
    let timer, pair, plain;
    try {
      if (task === "delete" && fields.confirmation.value !== selected.name) throw Error(t.confirmName);
      let result;
      if (archive) {
        const { method, instance } = archiveInfo(archive);
        pair = method === "passkey" ? await passkey(false)
          : method === "password" ? await passwordKey(fields.pass.value,instance)
          : await readKey(fields.file.files[0], fields.pass.value);
        plain = await restore(pair, archive);
        result = await request(t,plain);
      } else {
        if (task === "restore") {
          progress.hidden = false;
          progress.removeAttribute("value");
          timer = setInterval(async () => {
            const response = await fetch(endpoint+"?progress", {headers}).catch(()=>null);
            if (response?.ok) {
              const {progress: value} = await response.json();
              if (value) [progress.max, progress.value] = [value[1], value[0]];
            }
          }, 600);
        }
        result = await request(t, {
          action:task, id:local.value, record:selected, confirmation:fields.confirmation.value,
          name:task === "create" ? fields.newName.value : name.value, sync:fields.sync.checked,
          password:fields.password.value, code:fields.code.value,
        });
        if (task === "download") {
          const a = document.createElement("a");
          a.href = URL.createObjectURL(await result.blob());
          a.download = info.name;
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        }
        if (result instanceof Uint8Array) {
          archive = result;
          fields.password.value = fields.code.value = "";
          const { method } = archiveInfo(archive);
          form.querySelector("fieldset").hidden = true;
          form.querySelector("fieldset").disabled = true;
          form.querySelector(".material").hidden = false;
          fields.file.closest("label").hidden = method === "passkey" || method === "password";
          fields.pass.closest("label").hidden = method === "passkey" || method === "ssh";
          message.textContent = t.restoreHelp+" "+t[method];
          return;
        }
      }
      dialog.close();
      if (result.session) return switched(result);
      if (task === "delete") await search();
      if (task === "rename") {
        box.querySelector("#remote-list").hidden = true;
        await reload();
        return;
      }
      await refresh();
    } catch (err) { fail(err); }
    finally {
      clearInterval(timer);
      progress.hidden = true;
      submit.disabled = false;
      pair?.secretKey?.fill(0);
      pair?.proof?.fill(0);
      pair?.blockKey?.fill(0);
      plain?.fill(0);
    }
  };
  try { await refresh(); } catch(err) { fail(err); }
}
