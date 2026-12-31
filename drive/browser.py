"""Compatibility for saved links and browsers with an older offline frontend."""

import json
import re

from aiohttp import web

from .catalog import LEGACY_SCHEME

FRONTEND = {"name": "tgvault", "version": "4.20.0"}

# El módulo principal también se importa desde otros módulos. Todos deben
# compartir la misma ruta, tanto en las precargas de Vite como en Workbox.
ASSET_PREFIX = "assets/tgvault-v3/"


def read_asset(assets, name):
    if name == "version.json":
        return json.dumps(FRONTEND).encode()
    content = assets.read(name)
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
