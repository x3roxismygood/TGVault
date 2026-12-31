"""Compatibility for saved links and browsers with an older offline frontend."""

import json
import re

from aiohttp import web

from .catalog import LEGACY_SCHEME

FRONTEND = {"name": "tgvault", "version": "4.20.0"}

# El módulo principal también se importa desde otros módulos. Todos deben
# compartir la misma ruta, tanto en las precargas de Vite como en Workbox.
ASSET_PREFIX = "assets/tgvault-v4/"

DELETE_HELP = {
    "es-ES": {
        "trashRetention": "Puedes restaurar los archivos desde la papelera hasta que los elimines definitivamente.",
        "skipSoftDeleteDes": "Omite la papelera. No podrás recuperar estos elementos desde TGVault.",
        "unlinkOnlyDes": "Elimina los elementos de TGVault y conserva sus bloques en Mensajes guardados, incluso si ejecutas la purga.",
    },
    "en-US": {
        "trashRetention": "You can restore files from the trash until you permanently delete them.",
        "skipSoftDeleteDes": "Skip the trash. You won't be able to restore these items in TGVault.",
        "unlinkOnlyDes": "Remove the items from TGVault but keep their blocks in Saved Messages, even after a purge.",
    },
}


def read_asset(assets, name):
    if name == "version.json":
        return json.dumps(FRONTEND).encode()
    content = assets.read(name)
    if name.startswith("locales/") and name.endswith("/application.json"):
        labels = json.loads(content)
        language = name.split("/")[1]
        if language in DELETE_HELP:
            labels["modals"].update(DELETE_HELP[language])
        else:
            labels["modals"]["trashRetention"] = DELETE_HELP["en-US"]["trashRetention"]
        content = json.dumps(labels, ensure_ascii=False).encode()
    if name.endswith((".js", ".mjs", ".json")):
        content = content.replace(" \xb7 ".encode(), b" - ").replace(
            " \u2022 ".encode(), b" - "
        )
        content = content.replace(LEGACY_SCHEME.capitalize().encode(), b"TGVault")
    if name.endswith((".js", ".mjs")):
        if name.startswith("assets/index-"):
            content = content.replace(
                b'id:"email",type:"email",name:"email"',
                b'id:"username",type:"text",name:"username"',
            ).replace(b'"login.email"', b'"setting.userName"')
            content = content.replace(
                b'"/session/prepare",{params:{email:',
                b'"/session/prepare",{params:{username:',
            )
            # Icono Person de la misma versión de la interfaz.
            content = content.replace(
                b'icon:l.jsx(P2,{}),autoComplete:"username webauthn"',
                b'icon:l.jsx(aSe,{}),autoComplete:"username webauthn"',
            )
        if name.startswith("assets/Pages-"):
            content = content.replace(b'"setting.useGravatar"', b'"fileManager.delete"')
        if name.startswith("assets/FrameManagerBundle-"):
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
            b"Invalid " + LEGACY_SCHEME.encode() + b" uri",
            "Ruta de TGVault no válida".encode(),
        )
        content = content.replace(b'"assets/', b'"' + ASSET_PREFIX.encode())
    return content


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


async def refresh_ui(request):
    # /api/ is excluded from all bundled versions' navigation fallbacks.
    # Only detach this application's root worker. Leave cookies, site storage,
    # other registrations and the Telegram connection alone.
    return web.Response(
        text="""<!doctype html><html lang="es"><meta charset="utf-8">
<title>Actualizar TGVault</title>
<p>Abriendo TGVault…</p><a href="/">Volver a mis archivos</a>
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
    "Cierra las otras pestañas de TGVault y recarga esta página.";
});
</script></html>""",
        content_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
        },
    )
