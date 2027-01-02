const text = key => window.tgvText("tgvault." + key);
const request = (method, body) => window.tgvIntegrityCall(method, body);

export async function integritySettings(panel) {
  if (!panel) return;
  let section = panel.querySelector("#integrity");
  if (section) return;
  section = document.createElement("details");
  section.id = "integrity";
  section.className = "box";
  section.innerHTML = `
    <summary data-label="integrityTitle"></summary>
    <style>
      #integrity input[role=switch] {appearance:none;width:36px;height:20px;flex-shrink:0;cursor:pointer;
        margin:0 12px 0 0;padding:2px;border-radius:12px;border:1px solid currentColor;color:var(--secondary)}
      #integrity input[role=switch]::before {content:"";display:block;width:14px;height:14px;background:currentColor;border-radius:50%}
      #integrity input[role=switch]:checked {background:#199de3;color:#171a1f;border-color:#199de3}
      #integrity input[role=switch]:checked::before {margin-inline-start:auto}
      #integrity input[role=switch]:disabled {opacity:.6}
      #integrity p {color:var(--secondary);font-size:13px;margin:0 0 12px}
      @media(forced-colors:active) {#integrity input[role=switch] {appearance:auto}}
    </style>
    <label><input role="switch" type="checkbox" name="verify_upload" disabled><strong data-label="verifyUpload"></strong></label>
    <p data-label="verifyUploadHelp"></p>
    <label><input role="switch" type="checkbox" name="verify_download" disabled><strong data-label="verifyDownload"></strong></label>
    <p data-label="verifyDownloadHelp"></p>
    <output aria-live="polite"></output>`;
  panel.querySelector(".overview").append(section);
  for (const tag of section.querySelectorAll("[data-label]"))
    tag.textContent = text(tag.dataset.label);
  const out = section.querySelector("output");
  try {
    const flags = await request("GET");
    if (flags.last) out.textContent = text("integrityDate") + ": " +
      new Date(flags.last * 1000).toLocaleString(document.documentElement.lang);
    for (const input of section.querySelectorAll("input")) {
      input.checked = flags[input.name];
      input.disabled = false;
      input.onchange = async () => {
        input.disabled = true;
        out.textContent = "";
        try {
          const saved = await request("PUT", { [input.name]: input.checked });
          input.checked = saved[input.name];
        } catch {
          input.checked = !input.checked;
          out.textContent = text("failed");
        } finally {
          input.disabled = false;
        }
      };
    }
  } catch {
    out.textContent = text("refresh");
  }
}

window.tgvVerify = ids => {
  if (document.getElementById("tgv-verify")) return;
  const dialog = document.createElement("dialog");
  dialog.id = "tgv-verify";
  dialog.setAttribute("aria-labelledby","tgv-check-title");
  dialog.innerHTML = `
    <style>
      #tgv-verify {width:min(440px,calc(100vw - 32px));box-sizing:border-box;overflow-wrap:anywhere;padding:24px;
        border:1px solid var(--line);border-radius:10px;background:#fff;color:#171a1f;box-shadow:0 12px 40px #0005}
      html:has(meta[name="theme-color"][content="#20242B" i]) #tgv-verify {background:#20242b;color:white}
      #tgv-verify::backdrop {background:#080e1980}
      #tgv-verify h2 {font-size:20px;margin:0 0 16px}
      #tgv-verify progress {width:100%;accent-color:#199de3;margin:8px 0}
      #tgv-verify p {margin:4px 0;font-size:14px}
      #tgv-verify footer {display:flex;flex-wrap:wrap;justify-content:flex-end;gap:8px;margin-top:16px}
      #tgv-verify button {border:1px solid var(--line);border-radius:6px;min-height:44px;background:transparent;color:inherit;
        font:inherit;padding:8px 12px;cursor:pointer}
      #tgv-verify button:last-child {color:#171a1f;background:#199de3}
    </style>
    <h2 id="tgv-check-title"></h2>
    <strong role="status"></strong>
    <progress aria-labelledby="tgv-check-title"></progress>
    <p></p><p></p><ul></ul>
    <footer><button hidden></button><button></button></footer>`;
  const [retry, close] = dialog.querySelectorAll("button");
  const [counts, last] = dialog.querySelectorAll("p");
  const title = dialog.querySelector("h2");
  const state = dialog.querySelector("strong");
  const progress = dialog.querySelector("progress");
  const issues = dialog.querySelector("ul");
  title.textContent = text("verifyFiles");
  retry.textContent = text("retry");
  let timer, running = false;
  function show(job) {
    running = job.state === "checking";
    progress.hidden = !running;
    if (job.total) {
      progress.max = job.total;
      progress.value = job.files;
    }
    state.textContent = text("integrity_" + job.state);
    counts.textContent = [text("integrityFiles") + ": " + job.files + "/" + job.total,
      text("integrityBlocks") + ": " + job.blocks, text("integrityErrors") + ": " + job.errors].join(" - ");
    last.textContent = job.last ? text("integrityDate") + ": " +
      new Date(job.last * 1000).toLocaleString(document.documentElement.lang) : "";
    issues.replaceChildren(...job.issues.map(issue => {
      const row = document.createElement("li");
      row.textContent = issue.name + ": " + text("integrity_" + issue.state);
      return row;
    }));
    close.textContent = text(running ? "cancel" : "close");
    retry.hidden = running || job.state === "checked";
  }
  async function check(method) {
    try {
      const {job} = await request(method, method === "POST" ? {ids} : undefined);
      if (!dialog.open) {
        if (method === "POST") await request("DELETE");
        return;
      }
      show(job);
      if (running) timer = setTimeout(() => check("GET"), 750);
    } catch {
      running = false;
      progress.hidden = true;
      state.textContent = text("failed");
      close.textContent = text("close");
      retry.hidden = false;
    }
  }
  retry.onclick = () => {
    retry.hidden = true;
    counts.textContent = last.textContent = "";
    progress.removeAttribute("value");
    progress.hidden = false;
    issues.replaceChildren();
    close.textContent = text("cancel");
    state.textContent = text("integrity_checking");
    check("POST");
  };
  close.onclick = () => dialog.close();
  dialog.onclose = () => {
    clearTimeout(timer);
    if (running) request("DELETE").catch(() => {});
    dialog.remove();
  };
  document.body.append(dialog);
  dialog.showModal();
  retry.onclick();
};
