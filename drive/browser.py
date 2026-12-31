"""Compatibility for saved links and browsers with an older offline frontend."""

from aiohttp import web

# El módulo principal también se importa desde otros módulos. Todos deben
# compartir la misma ruta, tanto en las precargas de Vite como en Workbox.
ASSET_PREFIX = "assets/tgvault-v1/"


def read_asset(assets, name):
    content = assets.read(name)
    if name.endswith((".js", ".mjs")):
        content = content.replace(b"cloudreve:", b"tgvault:")
        content = content.replace(b'"assets/', b'"' + ASSET_PREFIX.encode())
    return content


# Cloudreve lee las carpetas ancladas antes de consultar la cuenta al servidor.
LINK_UPGRADE = r"""<script>
(() => {
  const legacy = /^(cloudreve|telegramdrive):(?=\/\/(my|trash)([/?#]|$))/;
  const url = new URL(location.href);
  const path = url.searchParams.get("path");
  if (path && legacy.test(path)) {
    url.searchParams.set("path", path.replace(legacy, "tgvault:"));
    history.replaceState(history.state, "", url);
  }

  const key = "cloudreve_session";
  const state = JSON.parse(localStorage.getItem(key));
  const pins = state?.sessions?.owner?.user?.pined?.filter(pin => legacy.test(pin.uri));
  if (!pins?.length) return;
  for (const pin of pins) pin.uri = pin.uri.replace(legacy, "tgvault:");
  localStorage.setItem(key, JSON.stringify(state));
})();
</script>"""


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
