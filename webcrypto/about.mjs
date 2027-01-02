const text = key => window.tgvText("tgvault.info." + key);
const date = value => new Date(value * 1000).toLocaleString(document.documentElement.lang || undefined);

function add(parent, tag, content) {
  const element = document.createElement(tag);
  if (content != null) element.textContent = content;
  parent.append(element);
  return element;
}

function link(parent, label, href) {
  const anchor = add(parent, "a");
  anchor.href = href;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  anchor.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 4h6v6m0-6L9 15m1-10H4v15h15v-6"/></svg>';
  anchor.append(text(label));
  return anchor;
}

function updates(section, info) {
  add(section, "h2", text("updates"));
  const state = add(section, "p");
  state.role = "status";
  const history = add(section, "dl");
  const actions = add(section, "div");
  const check = add(actions, "button", text("check"));
  const news = link(actions, "news", info.links.changes);
  const download = link(actions, "download", info.links.releases);
  const help = add(section, "p", text(info.diagnostics.installation + "Help"));
  const label = add(section, "label");
  const automatic = add(label, "input");
  automatic.type = "checkbox";
  label.append(text("auto"));
  function show({update, automatic: enabled}) {
    state.textContent = text(update.state);
    automatic.checked = enabled;
    history.replaceChildren();
    for (const key of ["latest", "published", "checked"]) {
      if (update[key] == null) continue;
      add(history, "dt", text(key));
      add(history, "dd", key === "latest" ? update[key] : date(update[key]));
    }
    news.href = update.news || info.links.changes;
    download.hidden = help.hidden = !update.download;
    if (update.download) download.href = update.download;
  }
  async function send(method, body) {
    check.disabled = automatic.disabled = true;
    if (method === "POST") state.textContent = text("checking");
    try {
      show(await window.tgvAboutCall(method, body));
    } catch {
      if (method === "PUT") automatic.checked = !automatic.checked;
      state.textContent = text("error");
    } finally {
      check.disabled = automatic.disabled = false;
    }
  }
  check.onclick = () => send("POST");
  automatic.onchange = () => send("PUT", {auto_update:automatic.checked});
  show(info);
}

function diagnostics(section, d) {
  add(section, "summary", text("technical"));
  const rows = add(section, "dl");
  const lines = [];
  function row(name, value) {
    if (value == null) return;
    add(rows, "dt", name);
    add(rows, "dd", value);
    lines.push(name + ": " + value);
  }
  row("TGVault", d.version);
  row("Cloudreve", d.cloudreve);
  row("Git", d.commit);
  row(text("build"), d.installation === "manual" ? text("manual") : ({windows:"Windows",git:"Git",docker:"Docker"})[d.installation]);
  row(text("uptime"), [Math.floor(d.uptime / 3600), Math.floor(d.uptime / 60) % 60, d.uptime % 60].map(n => String(n).padStart(2, "0")).join(":"));
  row(text("service"), text(d.service));
  row(text("os"), d.os);
  row("Python", d.python);
  row("Telethon", d.telethon);
  row("cryptg", d.cryptg);
  row("SQLite", d.sqlite);
  row("SQLCipher", d.sqlcipher);
  row("Telegram", text(d.telegram));
  if (d.account) row(text("account"), d.account === "Premium" ? d.account : text("free"));
  row(text("queue"), text(d.queue));
  row(text("pendingFiles"), d.pendingFiles);
  row(text("pendingBlocks"), d.pendingBlocks);
  if (d.protection) row(text("protection"), window.tgvText("tgvault." + d.protection));
  row("Service worker", text(navigator.serviceWorker?.controller ? "active" : "inactive"));
  row(text("sync"), text(d.sync));
  row(text("last"), d.last ? date(d.last) : text("never"));
  row(text("verifyUpload"), text(d.verify_upload ? "yes" : "no"));
  row(text("verifyDownload"), text(d.verify_download ? "yes" : "no"));
  const copy = add(section, "button", text("copy"));
  const status = add(section, "p");
  status.role = "status";
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      status.textContent = text("copied");
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(rows);
      status.textContent = text("copyError");
    }
  };
}

function license(parent, title, id) {
  const item = add(parent, "details");
  add(item, "summary", title);
  const pre = add(item, "pre");
  pre.tabIndex = 0;
  item.ontoggle = async () => {
    if (!item.open || pre.textContent) return;
    pre.textContent = "…";
    try {
      pre.textContent = (await window.tgvAboutCall("GET", undefined, id)).text;
    } catch {
      pre.textContent = text("unavailable");
      item.ontoggle = null;
    }
  };
}

customElements.define("tgv-about", class extends HTMLElement {
  async connectedCallback() {
    let info;
    try {
      info = await window.tgvAboutCall("GET");
    } catch {
      this.textContent = text("unavailable");
      return;
    }
    if (!this.isConnected) return;
    const d = info.diagnostics;
    const head = add(this, "section");
    for (const theme of ["light", "dark"]) {
      const logo = add(head, "img");
      logo.src = "/brand/" + theme + ".svg";
      logo.alt = "TGVault";
      logo.className = theme;
    }
    add(head, "strong", text("installed") + ": " + d.version + " (" + (info.channel === "beta" ? "Beta" : text(info.channel)) + ")");
    add(head, "p", text("description"));
    updates(add(this, "section"), info);
    const links = add(this, "section");
    add(links, "h2", text("links"));
    const grid = add(links, "nav");
    for (const [label, href] of Object.entries(info.links)) link(grid, label, href);
    diagnostics(add(this, "details"), d);
    const credits = add(this, "section");
    add(credits, "h2", text("credits"));
    add(credits, "p", text("author") + ": " + info.author);
    license(credits, "TGVault (GPL-3.0-only)", "project");
    const third = add(credits, "details");
    add(third, "summary", text("third"));
    license(third, "Cloudreve " + (d.cloudreve || "") + " (GPL-3.0)", "cloudreve");
    license(third, text("notices"), "crypto");
    const packages = add(third, "ul");
    for (const [name, pkg] of Object.entries(info.packages))
      add(packages, "li", name + " " + pkg.version + (pkg.license ? " (" + pkg.license + ")" : ""));
    const notices = add(this, "footer");
    add(notices, "p", text("notice"));
    add(notices, "p", text("warning"));
  }
});
