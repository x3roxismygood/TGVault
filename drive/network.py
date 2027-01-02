import asyncio
import errno
import json
import os
import socket
import time
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

from aiohttp import web

from . import tls
from .catalog import meta, set_meta
from .i18n import label

HTTPS_PORT = 5213
LOCAL = web.RequestKey("local", bool)
LAN = tuple(
    ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
TAILSCALE = ip_network("100.64.0.0/10")
PRIVATE = (*LAN, TAILSCALE)
ULA = ip_network("fc00::/7")
LOOPBACK = ip_network("127.0.0.0/8")


def client_ip(value):
    ip = ip_address(value)
    return getattr(ip, "ipv4_mapped", None) or ip


def networks(mode, ranges):
    if mode == "local":
        return ()
    if mode == "lan":
        return LAN
    if mode != "custom" or not isinstance(ranges, str) or not ranges.strip():
        raise ValueError
    allowed = []
    for line in ranges.splitlines():
        entry = line.strip()
        if not entry:
            continue
        if "/" in entry and not entry.split("/", 1)[1].isdecimal():
            raise ValueError
        subnet = ip_network(entry)
        if subnet.version != 4 or not any(
            subnet.subnet_of(net) for net in (*PRIVATE, LOOPBACK)
        ):
            raise ValueError
        allowed.append(subnet)
    return tuple(allowed)


def addresses():
    ips = set()
    primary = None
    # El nombre del equipo puede resolver solo a 127.0.1.1 en Linux.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.168.1.1", 80))
            primary = ip_address(sock.getsockname()[0])
            ips.add(primary)
    except OSError:
        pass
    try:
        hosts = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        hosts = []
    for info in hosts:
        address = info[4][0]
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind((address, 0))
                ips.add(ip_address(address))
        except OSError:
            continue
    return sorted(
        (ip for ip in ips if any(ip in net for net in PRIVATE)),
        key=lambda ip: (ip != primary, ip),
    )


class Network:
    def __init__(self, db, host, port):
        self.db = db
        self.port = port
        self.external = "TD_LISTEN" in os.environ
        self.mode, self.ranges = (
            ("local", "")
            if self.external
            else json.loads(meta(db, "network", '["local",""]'))
        )
        self.allowed = networks(self.mode, self.ranges)
        self.host = host if self.external or self.mode == "local" else "0.0.0.0"
        self.setup = "" if self.external else meta(db, "tls", "")
        self.context = self.ca = self.secure = None
        self.local_url = f"https://localhost:{HTTPS_PORT}"
        self.site = urlsplit(meta(db, "site", ""))
        try:
            self.proxies = {
                client_ip(ip.strip())
                for ip in os.getenv("TD_TRUSTED_PROXIES", "").split(",")
                if ip.strip()
            }
        except ValueError:
            raise ValueError(
                "TD_TRUSTED_PROXIES requiere direcciones IP separadas por comas"
            ) from None

    def remote(self, req):
        peer = client_ip(req.remote)
        if peer in self.proxies:
            value = req.headers.get("X-Forwarded-For")
            if value:
                try:
                    return client_ip(value.rsplit(",", 1)[-1].strip())
                except ValueError:
                    raise web.HTTPForbidden() from None
            if not self.external:
                raise web.HTTPForbidden()
        return peer

    def check(self, req):
        if not req.remote:
            raise web.HTTPForbidden()
        peer = client_ip(req.remote)
        forwarded = peer in self.proxies
        proto = (
            req.headers.get("X-Forwarded-Proto", "http") if forwarded else req.scheme
        )
        if (
            len(req.headers.getall("Host", [])) != 1
            or len(req.headers.getall("Origin", [])) > 1
            or proto not in ("http", "https")
            or forwarded
            and any(
                len(req.headers.getall(name, [])) > 1
                for name in ("X-Forwarded-For", "X-Forwarded-Proto")
            )
        ):
            raise web.HTTPForbidden()
        ip = self.remote(req)
        host = req.headers["Host"].lower()
        address, port = req.transport.get_extra_info("sockname")[:2]
        loopback_port = (
            self.external
            and os.getenv("TD_INSTALLATION") == "docker"
            and os.getenv("TD_SETUP_LOCAL") == "1"
            and not any(
                k.lower().startswith(("forwarded", "x-forwarded-")) for k in req.headers
            )
            and any(peer in net for net in PRIVATE)
        )
        local = (
            (peer.is_loopback or loopback_port)
            and not forwarded
            and host
            in {f"{name}:{port}" for name in ("localhost", "127.0.0.1", "[::1]")}
        )
        if not self.external and not (
            (ip.is_loopback and not forwarded) or any(ip in net for net in self.allowed)
        ):
            raise web.HTTPForbidden()
        # El destino real del socket pertenece al servidor, aunque cambie por DHCP.
        destination = client_ip(address)
        literal = f"[{destination}]" if destination.version == 6 else str(destination)
        direct = (
            not forwarded
            and host == f"{literal}:{port}"
            and any(destination in net for net in (*PRIVATE, ULA))
            and (ip.is_loopback or any(ip in net for net in (*PRIVATE, ULA)))
        )
        if (
            not local
            and not direct
            and (
                proto != self.site.scheme
                or host != self.site.netloc.lower()
                or self.site.hostname in ("localhost", "127.0.0.1", "::1")
            )
        ):
            raise web.HTTPForbidden()
        origin = f"{proto}://{host}"
        if req.headers.get("Origin", origin) != origin:
            raise web.HTTPForbidden()
        req[LOCAL] = local
        return local, proto == "https"

    async def settings(self, req):
        if self.external:
            return {"locked": "networkEnv"}
        if not req[LOCAL]:
            return {"locked": "networkLocal"}
        ips = await asyncio.to_thread(addresses)
        urls = []
        if self.context:
            urls = [f"https://{ip}:{HTTPS_PORT}" for ip in ips]
        if self.site.scheme == "https":
            urls.insert(0, self.site.geturl())
        return {
            "tls": self.setup,
            "ready": self.context is not None,
            "strict": [
                m for m in ("enhanced", "maximum") if meta(self.db, "https_" + m) == "1"
            ],
            "localUrl": self.local_url,
            "secureUrls": urls,
            "mode": self.mode,
            "ranges": self.ranges,
            "urls": [f"http://{ip}:{self.port}" for ip in ips if ip not in TAILSCALE],
            "tailscale": [f"http://{ip}:{self.port}" for ip in ips if ip in TAILSCALE],
        }

    async def listen(self, host, port, context=None):
        if self.external or os.name != "nt":
            listener = web.TCPSite(self.runner, host, port, ssl_context=context)
        else:
            # En Windows un bind a 0.0.0.0 puede compartir puerto con otra aplicación.
            sock = socket.socket()
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((host, port))
                listener = web.SockSite(self.runner, sock, ssl_context=context)
            except OSError:
                sock.close()
                raise
        try:
            await listener.start()
        except BaseException:
            await listener.stop()
            raise
        return listener

    async def start(self, runner):
        self.runner = runner
        self.listener = await self.listen(self.host, self.port)
        if self.setup:
            try:
                await self.configure(self.setup)
            except web.HTTPException:
                print(
                    "No se pudo iniciar HTTPS. Revisa el puerto y el certificado o ejecuta network-reset."
                )

    async def configure(self, setup, mode=None, strict=False):
        if setup not in ("auto", "manual", ""):
            raise web.HTTPBadRequest()
        if setup != self.setup and any(
            meta(self.db, "https_" + m) == "1" for m in ("enhanced", "maximum")
        ):
            raise web.HTTPConflict(text=label("tlsInUse"))
        context = ca = None
        ips = await asyncio.to_thread(addresses) if setup == "auto" else []
        if setup:
            try:
                root = self.db.path.parent
                if root.parent.name == "catalogs":
                    root = root.parent.parent / "instance"
                context, ca = await asyncio.to_thread(
                    tls.context,
                    root / "tls",
                    setup,
                    ips,
                    (*PRIVATE, LOOPBACK),
                )
            except (OSError, ValueError, TypeError):
                raise web.HTTPBadRequest(text=label("tlsInvalid")) from None
        changes = {}
        if mode:
            changes = {"tls": setup, "https_" + mode: int(strict)}
        await self.bind(self.host, context, changes)
        self.setup, self.ca = setup, ca
        self.ips, self.issued = ips, time.monotonic()

    async def renew(self, lock):
        while True:
            await asyncio.sleep(3600)
            async with lock:
                if self.setup != "auto":
                    continue
                if (
                    self.context
                    and time.monotonic() - self.issued < 30 * 86400
                    and self.ips == await asyncio.to_thread(addresses)
                ):
                    continue
                try:
                    await self.configure("auto")
                except web.HTTPException:
                    print("No se pudo renovar el certificado HTTPS de TGVault.")

    async def change(self, mode, ranges):
        allowed = networks(mode, ranges)
        host = "127.0.0.1" if mode == "local" else "0.0.0.0"
        if mode != "custom":
            ranges = ""
        await self.bind(host, self.context, {"network": json.dumps([mode, ranges])})
        self.mode, self.ranges, self.allowed = mode, ranges, allowed

    async def bind(self, host, context, changes):
        move = host != self.host
        replace = move or context is not self.context
        if move:
            await self.listener.stop()
            self.listener = None
        if replace and self.secure:
            await self.secure.stop()
            self.secure = None
        try:
            if move:
                self.listener = await self.listen(host, self.port)
            if replace and context:
                self.secure = await self.listen(host, HTTPS_PORT, context)
            if changes:
                with self.db:
                    for key, value in changes.items():
                        set_meta(self.db, key, value)
        except BaseException as exc:
            if move:
                if self.listener:
                    await self.listener.stop()
                self.listener = await self.listen(self.host, self.port)
            if replace:
                if self.secure:
                    await self.secure.stop()
                    self.secure = None
                if self.context:
                    self.secure = await self.listen(self.host, HTTPS_PORT, self.context)
            if isinstance(exc, OSError):
                key = "networkBusy" if exc.errno == errno.EADDRINUSE else "networkBind"
                raise web.HTTPConflict(text=label(key)) from None
            raise
        self.host, self.context = host, context


NETWORK = web.AppKey("network", Network)
