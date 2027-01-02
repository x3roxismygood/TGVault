"""Compatibility for saved links and browsers with an older offline frontend."""

import hashlib
import json
import re
from pathlib import Path

from aiohttp import web

from . import compat
from .catalog import LEGACY_SCHEME
from .i18n import LANGUAGES, label, language

FRONTEND = {"name": "tgvault", "version": compat.installed_version()}

LOCALES = {
    "locales/" + path.parent.name + "/" + path.name: path.read_bytes()
    for path in Path(__file__).with_name("locales").glob("*/*.json")
}


def asset_prefix(archive):
    # Los imports relativos de Vite comparten ruta. También versionamos las
    # sustituciones que se aplican aquí, aunque no cambie el ZIP.
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256")
    digest.update(Path(__file__).read_bytes())
    digest.update(Path(compat.__file__).read_bytes())
    digest.update(LEGACY_SCHEME.encode())
    return f"assets/tgvault-{digest.hexdigest()[:16]}/"


def render_page(shell, prefix, sidebar, description, client):
    compat.entry_script(shell)
    html = shell.replace(b"/assets/", b"/" + prefix.encode())
    # El módulo inicia las traducciones y necesita que vault.js ya esté cargado.
    html = html.replace(b'<script async type="module"', b'<script type="module"', 1)
    html = html.replace(b"<head>", b"<head>" + LINK_UPGRADE.encode(), 1)
    for key, value in {
        "siteName": "TGVault",
        "siteDes": description,
        "siteScript": sidebar.replace("{homeRoutes}", json.dumps(compat.HOME_ROUTES))
        + f'<script src="/brand/vault.js?v={{version}}" data-session="{LEGACY_SCHEME}_session"></script>',
        "pwa_small_icon": "/brand/favicon.ico",
        "pwa_medium_icon": "/brand/192.png",
    }.items():
        html = html.replace(("{" + key + "}").encode(), value.encode())
    html = html.replace(b''' media="print" onload="this.media='all'"''', b"")
    html = html.replace(b",maximum-scale=1,minimum-scale=1,shrink-to-fit=no", b"")
    revision = hashlib.sha256(html + client).hexdigest()[:16]
    return html.replace(b"{version}", revision.encode()), revision


def streaming_upload(content):
    download = b"else window.location.assign(s.urls[0].url)"
    if content.count(download) != 1:
        raise ValueError("Ha cambiado la transferencia de archivos")
    content = content.replace(
        download,
        b"else window.tgvDownload(e,s.urls[0].url,()=>n(vg(e,t)),"
        b"(id,method)=>n(Ee('/file/transfer/'+id,{method},{...$e,bypassSnackbar:()=>true})))",
    )
    for anchor, replacement in (
        (
            b"class CM extends _a{async uploadChunk(t)",
            (
                b"class CM extends _a{constructor(...a){super(...a);this.upload=()=>window.tgvUpload(this,W5e,"
                b"id=>lc.dispatch(Ee('/file/upload/'+id,{method:'GET',cancelToken:this.cancelToken.token},"
                b"{...$e,bypassSnackbar:()=>true})),()=>g0(this.task,this.logger))}async uploadChunk(t)"
            ),
        ),
        (
            b'headers:{"Content-Type":"application/octet-stream",...i&&{"X-Expected-Entity-Length"',
            b'headers:{"X-TGV-Stream":"1","Content-Type":"application/octet-stream",...i&&{"X-Expected-Entity-Length"',
        ),
        (
            b"o&&o.session&&o.session.expires<",
            b"o&&o.session&&!o.session.prefix&&o.session.expires<",
        ),
        (
            b"(!(t instanceof pr&&t.Retryable())||!X5e.includes(this.task.policy.type))",
            b"!this.task.session?.prefix&&(!(t instanceof pr&&t.Retryable())||!X5e.includes(this.task.policy.type))",
        ),
    ):
        if content.count(anchor) != 1:
            raise ValueError(f"Ha cambiado la subida por bloques: {anchor!r}")
        content = content.replace(anchor, replacement)
    return content


def transfer_panel(content):
    # Conservamos el diálogo, los controles y la lista virtual de la interfaz.
    # Las filas de reanudación siguen usando su selector de archivos original.
    subscribe = b"o.useSyncExternalStore(window.tgvTransfers.subscribe,window.tgvTransfers.snapshot)"
    for anchor, replacement in (
        (
            b"i=M(a=>a.globalState.uploadTaskCount)",
            b"revision=" + subscribe + b",i=M(a=>a.globalState.uploadTaskCount)",
        ),
        (
            b'return i?e.jsx(T,{sx:{position:"relative"}',
            b'return i||window.tgvTransfers.count()?e.jsx(T,{sx:{position:"relative"}',
        ),
        (
            b'title:s("uploader.uploadList"),enterDelay:0,children:e.jsx(K,{onClick:n',
            (
                b'title:s("tgvault.transfers"),enterDelay:0,children:e.jsx(K,{'
                b'"aria-label":s("tgvault.transfers"),onClick:n'
            ),
        ),
        (
            b'badgeContent:i,color:"secondary",children:e.jsx(Pd,{})',
            (
                b'badgeContent:0,color:"secondary",children:e.jsx("span",{'
                b'className:"tgv-transfer-icon",ref:window.tgvTransfers.badge,children:e.jsx(Pd,{})})'
            ),
        ),
        (
            b"r.processedSize/r.totalSize*100",
            b"window.tgvTransfers.percent()",
        ),
        (
            b'children:c("uploadTasks")',
            b'children:window.tgvText("tgvault.transfers")',
        ),
        (
            b"const A=n.filter(gn[v]).sort(id[_])",
            b"const A=window.tgvTransfers.rows(n,gn[v],v).sort(window.tgvTransfers.compare(_))",
        ),
        (
            b"itemContent:(z,B)=>e.jsx(Qc,",
            b'itemContent:(z,B)=>B.mount?e.jsx("div",{ref:B.mount},B.id):e.jsx(Qc,',
        ),
        (
            b"[n,x,m,v,_,C]",
            b"[n,x,m,v,_,C," + subscribe + b"]",
        ),
        (
            b"cleanFinished:()=>l(A=>A.filter(gn.ongoing))",
            b"cleanFinished:()=>{window.tgvTransfers.clear();l(A=>A.filter(gn.ongoing))}",
        ),
    ):
        if content.count(anchor) != 1:
            raise ValueError(f"Ha cambiado el panel de transferencias: {anchor!r}")
        content = content.replace(anchor, replacement)
    return content


def file_details(content):
    dates = (
        b'l.jsx(Hr,{title:t("application:fileManager.createdAt"),content:l.jsx(gs,{variant:"body2",datetime:e.created_at})}),'
        b'l.jsx(Hr,{title:t("application:fileManager.modifiedAt"),content:l.jsx(gs,{variant:"body2",datetime:e.updated_at})}),'
    )
    if content.count(dates) != 2:
        raise ValueError("Han cambiado las fechas del panel de detalles")
    content = content.replace(dates, b"", 1)
    for old, new in (
        (
            b'l.jsx(Hr,{title:t("fileManager.parentFolder")',
            b'l.jsx(Hr,{title:t("fileManager.folder")',
        ),
        (b't("application:fileManager.createdAt")', b't("tgvault.created")'),
        (b't("application:fileManager.modifiedAt")', b't("tgvault.modified")'),
        (
            b'l.jsx(Hr,{title:t("application:fileManager.storageUsed"),content:e.extended_info?p(e.extended_info.storage_used):l.jsx(un,{variant:"text",width:75})})',
            b'l.jsx(Hr,{title:t("tgvault.protection"),content:vaultProtection(e,t)})',
        ),
        (
            b'content:s===void 0?l.jsx(un,{variant:"text",width:75}):l.jsx(Mo,{href:"#",onClick:v,underline:"hover",children:t("fileManager.calculate")})',
            b'content:e.extended_info?p(e.size):l.jsx(un,{variant:"text",width:75})',
        ),
        (b",l.jsx(OSe,{target:e})", b""),
        (b"v=m.useMemo(()=>Aj(t),[t])", b"v=useFileBadges(t)"),
        (
            b"d.map(x=>l.jsx(Du,",
            b'd.map(x=>x.protection?l.jsx(Z2,{size:"small",label:x.protection,"data-tgv-key":x.recipient,ref:window.tgvBadge}, "protection"):l.jsx(Du,',
        ),
    ):
        if content.count(old) != 1:
            raise ValueError(f"Ha cambiado el panel de detalles: {old[:64]!r}")
        content = content.replace(old, new, 1)
    return content + FILE_BADGES


# Aj solo lee las etiquetas del usuario. La lista muestra aparte el modo de cifrado.
FILE_BADGES = b"""
function vaultProtection(file, t) {
  const mode = file.metadata?.["tgv:mode"];
  const key = file.metadata?.["tgv:recipient"];
  const name = mode === "import" ? "standard" : mode === "inherited" ? "oldEncryption" : mode;
  return t("tgvault." + (name || "unknown")) + (key ? ": " + key.slice(0, 8) : "");
}

function useFileBadges(file) {
  const {t} = ze();
  const tags = Aj(file) || [];
  const mode = file.metadata?.["tgv:mode"];
  if (mode === "maximum" || mode === "enhanced" || mode === "inherited")
    tags.unshift({protection: vaultProtection(file, t), recipient: file.metadata["tgv:recipient"]});
  return tags;
}
"""


def read_asset(assets, name, prefix):
    if name == "version.json":
        return json.dumps(FRONTEND).encode()
    content = LOCALES[name] if name in LOCALES else assets.read(name)
    if name.startswith("locales/") and name.endswith("/application.json"):
        labels = json.loads(content)
        locale = name.split("/")[1]
        messages = LANGUAGES[locale]
        labels["tgvault"] = {
            k: v for k, v in messages.items() if k not in ("application", "markdown")
        }
        labels["fileManager"].update(
            dropFileHere=messages["empty"],
            uploadFile=messages["uploadFile"],
            upload=messages["upload"],
            retry=messages["retry"],
        )
        for key in ("trashRetention", "skipSoftDeleteDes", "unlinkOnlyDes"):
            labels["modals"][key] = messages[key]
        for group, values in messages.get("application", {}).items():
            labels.setdefault(group, {}).update(values)
        content = json.dumps(labels, ensure_ascii=False).encode()
    elif name.startswith("locales/") and name.endswith("/common.json"):
        labels = json.loads(content)
        errors = labels["errors"]
        errors["50005"] = errors["50005"].removesuffix(" ({{message}})")
        content = json.dumps(labels, ensure_ascii=False).encode()
    elif name.startswith("locales/") and name.endswith("/markdown_editor.json"):
        labels = json.loads(content)
        for group, values in LANGUAGES[name.split("/")[1]].get("markdown", {}).items():
            labels.setdefault(group, {}).update(values)
        content = json.dumps(labels, ensure_ascii=False).encode()
    if name.endswith((".js", ".mjs", ".json")):
        content = content.replace(" \xb7 ".encode(), b" - ").replace(
            " \u2022 ".encode(), b" - "
        )
        content = content.replace(LEGACY_SCHEME.capitalize().encode(), b"TGVault")
    if name.endswith((".js", ".mjs")):
        if name == "assets/pdfjs/pdf.mjs":
            # La clave está en la pestaña que abre el visor. Tanto la primera
            # petición como los rangos deben pasar por su service worker.
            fetch = b"fetch(url, createFetchOptions("
            if content.count(fetch) != 2:
                raise ValueError("Ha cambiado la lectura de PDF")
            content = content.replace(fetch, b"window.parent." + fetch)
        if name.startswith("assets/index-"):
            if (
                b"application:fileManager.basicInfo" in content
                or b'"/session/prepare"' in content
            ):
                content = streaming_upload(file_details(content))
                content = compat.adapt_menu(compat.login(content))
                content = content.replace(
                    b"c.showResetThumb=c.hasFile", b"c.showResetThumb=false&&c.hasFile"
                )
                content = content.replace(
                    b"c.showMore=c.showVersionControl||c.showManageShares||c.showCreateArchive||c.showDirectLinkManagement||c.showResetThumb",
                    b"c.showMore=false",
                )
            # El cliente guarda los idiomas en local durante siete días.
            content = (
                content.replace(b"backends:[d3,a3]", b"backends:[a3]")
                .replace(
                    b'i==null||i.addEventListener("controlling",y=>{y.isUpdate&&window.location.reload()}),',
                    b"",
                )
                .replace(
                    b'{code:"es-ES",displayName:"Espa',
                    b'{code:"eu-ES",displayName:"Euskara"},{code:"es-ES",displayName:"Espa',
                )
                .replace(
                    b'document.documentElement.setAttribute("lang",e)',
                    b'document.documentElement.setAttribute("lang",e);'
                    b"window.tgvText=k=>Le.t(k);"
                    b'window.tgvLanguage(Le.resolvedLanguage,Le.getResourceBundle(Le.resolvedLanguage,"application")?.tgvault)',
                )
            )
            # El formateador incluido solo registra tiempos relativos en inglés y chino.
            content = (
                content.replace(
                    b"return Hv[e]||Hv.en_US",
                    b"return (n,i)=>window.tgvRelativeTime(n,whe[Math.floor(i/2)])",
                )
                .replace(
                    b"navigator.languages[0]||navigator.language",
                    b"document.documentElement.lang||navigator.language",
                )
                .replace(
                    b".toLocaleString()",
                    b".toLocaleString(document.documentElement.lang||undefined)",
                )
            )
            content = (
                content.replace(
                    b"dateAdapter:X2e,children:",
                    b"dateAdapter:X2e,...window.tgvCalendar(Jt),children:",
                )
                .replace(b'localeText:{clearButtonLabel:"Vider"},', b"")
                .replace(
                    b'"aria-label":"pagination navigation"',
                    b'"aria-label":Le.t("tgvault.page")',
                )
                .replace(b"getItemAriaLabel:d=FJ", b"getItemAriaLabel:d=window.tgvPage")
            )
            for field, key in {
                "clearText:b": "tgvault.clear",
                "closeText:y": "tgvault.close",
                "closeText:i": "tgvault.close",
                "openText:et": "fileManager.open",
                "loadingText:Q": "tgvault.loading",
                "noOptionsText:ye": "modals.noResults",
            }.items():
                content = re.sub(
                    field.encode() + rb'="[^"]+"',
                    f'{field}=Le.t("{key}")'.encode(),
                    content,
                )
            # La fila móvil ya incluye el tamaño y la fecha bajo el nombre.
            content = content.replace(
                b'layout:"grid",show_thumb:',
                b'layout:matchMedia("(max-width:599px)").matches?"list":"grid",show_thumb:',
            ).replace(
                b"list_view_columns:[{type:on.name},",
                b'list_view_columns:matchMedia("(max-width:599px)").matches?'
                b"[{type:on.name}]:[{type:on.name},",
            )
            if b"y==kr.Empty&&l.jsx(Wwe,{})" in content:
                content = (
                    content.replace(
                        b'n("fileManager.orClickUploadButton")',
                        b"l.jsx(VaultUpload,{empty:true})",
                    )
                    .replace(
                        b"y==kr.Empty&&l.jsx(Wwe,{})",
                        b"y==kr.Empty&&l.jsx(Wwe,{}),r&&o==Ct.main&&"
                        b"[kr.GridView,kr.ListView,kr.GalleryView].includes(y)&&l.jsx(VaultUpload,{})",
                    )
                    .replace(
                        b'rg,{severity:"warning",children:[l.jsxs(qT,{children:[" ",c("application:fileManager.listError")',
                        b'rg,{severity:"warning",action:l.jsx(Tu,{onClick:()=>r(nl(s)),'
                        b'children:c("fileManager.retry",{defaultValue:c("fileManager.refresh")})}),'
                        b'children:[l.jsxs(qT,{children:[" ",c("application:fileManager.listError")',
                    )
                    + UPLOAD_BUTTON
                )
        if name.startswith("assets/DarkThemeSwitcher-"):
            content = content.replace(
                b'"aria-label":"Platform"',
                b'"data-tgv-theme":"","aria-label":o("setting.darkMode")',
            )
        if name.startswith("assets/Pages-"):
            content = compat.settings(content)
            content = (
                content.replace(b'"setting.useGravatar"', b'"fileManager.delete"')
                .replace(
                    b'"aria-label":"Platform"', b'"aria-label":i("setting.syncView")'
                )
                .replace(
                    b'"aria-label":"Folder click action"',
                    b'"aria-label":i("setting.folderClickAction")',
                )
            )
        if name.startswith("assets/FrameManagerBundle-"):
            content = transfer_panel(content).replace(
                b'lang:t("artPlayerLocaleCode",{ns:"common"})',
                b"...window.tgvPlayer()",
            )
            for original, key in {
                "open drawer": "tgvault.menu",
                "Close": "tgvault.close",
                "time-indicator": "fileManager.duration",
                "loop mode": "fileManager.repeatMode",
                "previous song": "tgvault.prev",
                "next song": "tgvault.forward",
                "play list": "fileManager.playlist",
                "Volume": "tgvault.volume",
            }.items():
                content = content.replace(
                    f'"aria-label":"{original}"'.encode(),
                    f'"aria-label":window.tgvText("{key}")'.encode(),
                )
            content = (
                content.replace(
                    b"K,{onClick:r=>s(en(Z.main,r))",
                    b'K,{"aria-label":t("fileManager.new"),onClick:r=>s(en(Z.main,r))',
                )
                .replace(
                    b"onClick:r=>s(en(Z.main,r))",
                    b'"data-tgv-new":"",onClick:r=>s(en(Z.main,r))',
                )
                .replace(
                    b'e.jsxs(ee,{onClick:u,children:[e.jsx(de,{children:e.jsx(Ti,{fontSize:"small"})}),e.jsx(X,{children:a("navbar.myProfile")})]}),',
                    b"",
                )
            )
            # El Tooltip original envuelve la casilla. Separarlo para que tocar la ayuda no la marque.
            content = (
                re.sub(
                    rb'e\.jsx\(ae,(?=\{title:t\("application:modals\.(skipSoftDelete|unlinkOnly)Des")',
                    b"e.jsx(DeleteOption,",
                    content,
                )
                + DELETE_OPTION
            )
        if b'children:"Powered by"' in content:
            # El pie de acceso es un componente separado del HTML configurable.
            content = re.sub(
                rb'return [^;]{1,120}component:"a",marginBottom:2,href:[^;]{1,500}'
                rb'children:"Powered by"[^;]{1,200}\]\}\)\}\)',
                b"return null",
                content,
                count=1,
            )
        content = content.replace(LEGACY_SCHEME.encode() + b":", b"tgvault:")
        content = content.replace(
            b'"Invalid ' + LEGACY_SCHEME.encode() + b' uri"',
            b'Le.t("tgvault.invalidURI")',
        )
        content = content.replace(b'"assets/', b'"' + prefix.encode())
    return content


# El selector del explorador conserva la carpeta de destino y el cifrado de la subida.
UPLOAD_BUTTON = b"""
function VaultUpload({empty}) {
  const {t} = ze("application");
  const dispatch = nt();
  const index = m.useContext(Gt);
  const folder = be(state => state.fileManager[index]);
  if (index !== Ct.main || !folder.list || folder.search_params || folder.current_fs === Kt.trash ||
      !new Gs(folder.list.props.capability).enabled(_r.create_file)) return null;
  return l.jsx(Tu, {
    className: empty ? "tgv-empty-upload" : "tgv-upload",
    variant: "contained", startIcon: l.jsx(kme, {}),
    onClick: () => dispatch(iM(index, x0.File)),
    children: t(empty ? "fileManager.uploadFile" : "fileManager.upload",
                {defaultValue: t("fileManager.uploadFiles")})
  });
}
"""


# React, JSX y Tooltip del propio FrameManagerBundle.
DELETE_OPTION = b"""
function DeleteOption({title, children}) {
  const [open, setOpen] = o.useState(false);
  const touch = matchMedia("(hover: none)").matches;
  const show = () => setOpen(true);
  const hide = () => setOpen(false);
  return e.jsxs("div", {className: "tgv-delete-option", children: [
    children,
    e.jsx(ae, {
      title, open, onOpen: show, onClose: hide, describeChild: true,
      placement: touch ? "top-end" : "right", arrow: true,
      disableHoverListener: touch, leaveTouchDelay: 5000,
      classes: {tooltip: "tgv-delete-tip", arrow: "tgv-delete-arrow"},
      children: e.jsx("button", {
        type: "button", "aria-label": children.props.label, onClick: show, onBlur: hide
      })
    })
  ]});
}
"""


# La interfaz lee las carpetas ancladas antes de consultar la cuenta al servidor.
LINK_UPGRADE = r"""<script>
(() => {
  const legacy = /^({legacy}|telegramdrive):(?=\/\/(my|trash)([/?#]|$))/;
  const url = new URL(location.href);
  const path = url.searchParams.get("path");
  if (path && legacy.test(path)) {
    url.searchParams.set("path", path.replace(legacy, "tgvault:"));
    history.replaceState(history.state, "", url);
  }

  const key = "{legacy}_session";
  const state = JSON.parse(localStorage.getItem(key));
  const pins = state?.sessions?.owner?.user?.pined?.filter(pin => legacy.test(pin.uri));
  if (!pins?.length) return;
  for (const pin of pins) pin.uri = pin.uri.replace(legacy, "tgvault:");
  localStorage.setItem(key, JSON.stringify(state));
})();
</script>""".replace("{legacy}", LEGACY_SCHEME)


# El HTML de Workbox carga vault.js desde la red. Solo esa navegación
# tiene que repetirse cuando el nuevo worker haya tomado el control.
UPDATE_PAGE = b"""
(async () => {
  const registration = await navigator.serviceWorker?.getRegistration("/");
  if (registration) {
    await registration.update();
    const worker = registration.installing || registration.waiting || registration.active;
    if (worker && worker.state !== "activated") {
      await new Promise((resolve, reject) => {
        worker.onstatechange = () => {
          if (worker.state === "activated") resolve();
          if (worker.state === "redundant") reject();
        };
      });
    }
  }
  location.reload();
})();
"""


async def refresh_ui(request):
    # /api/ is excluded from all bundled versions' navigation fallbacks.
    # Only detach this application's root worker. Leave cookies, site storage,
    # other registrations and the Telegram connection alone.
    page = """<!doctype html><html lang="{language}"><meta charset="utf-8">
<title>{update}</title>
<p>{opening}</p><a href="/">{goBack}</a>
<script>
(async () => {
  if ("serviceWorker" in navigator) {
    const root = new URL("/", location.origin).href;
    const registration = await navigator.serviceWorker.getRegistration(root);
    if (registration?.scope === root &&
        registration.active?.scriptURL === root + "sw.js") {
      await registration.unregister();
    }
  }
  location.replace("/");
})().catch(() => {
  document.querySelector("p").textContent =
    {closeTabs};
});
</script></html>"""
    for key in ("update", "opening", "goBack"):
        page = page.replace("{" + key + "}", label(key))
    page = page.replace(
        "{closeTabs}", json.dumps(label("closeTabs"), ensure_ascii=False)
    )
    return web.Response(
        text=page.replace("{language}", language.get()),
        content_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
        },
    )
