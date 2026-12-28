"""Compatibility for saved links and browsers with an older offline frontend."""

from aiohttp import web

# Installed through Cloudreve's siteScript placeholder. Workbox serves the
# cached home page directly for navigations, so not every URL reaches Python.
LINK_UPGRADE = """<script>
(() => {
  const url = new URL(location.href);
  const path = url.searchParams.get("path");
  if (!path || !/^(tgvault|telegramdrive):\\/\\/(my|trash)([/?#]|$)/.test(path)) return;
  url.searchParams.set("path", "cloudreve:" + path.slice(path.indexOf(":") + 1));
  history.replaceState(history.state, "", url);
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
