import asyncio
import json
import os
import platform
import re
import sqlite3
import time
from contextlib import closing, suppress
from datetime import datetime
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path

import aiohttp
import sqlcipher3
from aiohttp import web

from . import __version__
from .browser import FRONTEND
from .catalog import meta, set_meta

ROOT = Path(__file__).resolve().parents[1]
OWNER = "x3roxismygood"
REPO = f"https://github.com/{OWNER}/TGVault"
LATEST = f"https://api.github.com/repos/{OWNER}/TGVault/releases/latest"
LINKS = {
    "repository": REPO,
    "docs": REPO + "#readme",
    "installation": REPO + "#inicio-r%C3%A1pido",
    "changes": REPO + "/blob/main/CHANGELOG.md",
    "releases": REPO + "/releases",
    "bug": REPO + "/issues/new",
    "idea": REPO + "/issues/new?title=Mejora%3A%20",
    "security": REPO + "/blob/main/SECURITY.md",
    "contribute": REPO + "/blob/main/CONTRIBUTING.md",
}
LICENSES = {
    "project": ROOT / "LICENSE",
    "cloudreve": ROOT / "vendor/cloudreve-ui/LICENSE",
    "crypto": ROOT / "webcrypto/NOTICE",
}
SEMVER = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*))?(?:\+[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*)?",
    re.ASCII,
)


def version(tag):
    match = SEMVER.fullmatch(tag) if isinstance(tag, str) and len(tag) < 100 else None
    if not match or (
        match[4]
        and any(
            x.isdigit() and x.startswith("0") and len(x) > 1
            for x in match[4].split(".")
        )
    ):
        raise ValueError("Versión no reconocida")
    return tuple(map(int, match.groups()[:3])), match[4]


def compare(local, remote):
    installed, preview = version(local)
    latest, suffix = version(remote)
    if suffix:
        raise ValueError("Se esperaba una versión estable")
    if installed < latest or (preview and installed == latest):
        return "available"
    if preview:
        return "preview"
    return "ahead" if installed > latest else "current"


def channel():
    _, pre = version(__version__)
    if not pre:
        return "stable"
    if pre.startswith("rc"):
        return "candidate"
    return "beta" if pre.startswith("beta") else "development"


def release(body, install):
    if (
        not isinstance(body, dict)
        or body.get("draft") is not False
        or body.get("prerelease") is not False
    ):
        raise ValueError("Publicación no válida")
    tag = body["tag_name"]
    state = compare(__version__, tag)
    published = datetime.fromisoformat(body["published_at"])
    if not published.tzinfo:
        raise ValueError("Fecha sin zona horaria")
    # Las URL y el texto de la publicación no se insertan en la interfaz.
    page = REPO + "/releases/tag/" + tag
    result = {
        "state": state,
        "latest": tag.removeprefix("v"),
        "news": page,
        "published": int(published.timestamp()),
    }
    if state == "available":
        name = f"TGVault-{tag}.zip"
        result["download"] = page
        if install == "manual" and any(
            isinstance(asset, dict) and asset.get("name") == name
            for asset in body.get("assets", [])
        ):
            result["download"] = REPO + f"/releases/download/{tag}/{name}"
    return result


def installation():
    kind = os.environ.get("TD_INSTALLATION")
    if kind in ("windows", "docker"):
        return kind
    return "git" if (ROOT / ".git").exists() else "manual"


def revision():
    folder = ROOT / ".git"
    head = folder / "HEAD"
    try:
        value = head.read_text(encoding="ascii").strip()
        if value.startswith("ref: refs/heads/"):
            ref = value.removeprefix("ref: ")
            if not re.fullmatch(r"refs/heads/[\w./-]+", ref) or ".." in ref:
                return None
            value = (folder / ref).read_text(encoding="ascii").strip()
        if re.fullmatch(r"[a-f0-9]{40,64}", value):
            return value[:10]
    except (OSError, UnicodeError):
        return None
    return None


@lru_cache(maxsize=1)
def components():
    packages = {}
    for package in (
        "aiohttp",
        "cryptography",
        "cryptg",
        "portalocker",
        "pypng",
        "pyvips",
        "pyvips-binary",
        "pywin32",
        "qrcode",
        "sqlcipher3",
        "Telethon",
    ):
        try:
            info = metadata(package)
        except PackageNotFoundError:
            continue
        license_id = info.get("License-Expression") or info.get("License")
        packages[package] = {
            "version": info["Version"],
            "license": license_id if license_id and len(license_id) < 60 else None,
        }
    with closing(sqlcipher3.connect(":memory:")) as db:
        cipher = db.execute("PRAGMA cipher_version").fetchone()
    return packages, cipher[0] if cipher else None


class About:
    def __init__(self, gw):
        self.gw = gw
        self.boot = time.monotonic()
        self.install = installation()
        self.etag = None
        self.cached = None
        self.next_check = 0
        self.update = {"state": "pending"}
        self.task = None
        self.lock = asyncio.Lock()

    @property
    def automatic(self):
        return meta(self.gw.db, "auto_update", "0") == "1"

    async def start(self):
        if self.automatic and not self.task:
            self.task = asyncio.create_task(self.periodic())

    async def periodic(self):
        while True:
            await self.check()
            await asyncio.sleep(86400)

    async def close(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def latest(self):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "TGVault"}
        if self.etag:
            headers["If-None-Match"] = self.etag
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client,
            client.get(LATEST, headers=headers, allow_redirects=False) as response,
        ):
            if response.status == 304 and self.cached:
                return self.cached
            if response.status in (403, 429):
                return {"state": "limited"}
            if response.status == 404:
                self.etag = self.cached = None
                return {"state": "empty"}
            if response.status != 200 or response.content_type != "application/json":
                return {"state": "error"}
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(data) + len(chunk) > 1024**2:
                    return {"state": "error"}
                data.extend(chunk)
            self.cached = release(json.loads(data), self.install)
            self.etag = response.headers.get("ETag")
            return self.cached

    async def check(self):
        async with self.lock:
            if self.next_check > time.monotonic():
                return
            try:
                result = await self.latest()
            except (aiohttp.ClientConnectionError, TimeoutError):
                result = {"state": "offline"}
            except (
                aiohttp.ClientError,
                ValueError,
                TypeError,
                KeyError,
                OverflowError,
                RecursionError,
            ):
                result = {"state": "error"}
            self.update = {**result, "checked": int(time.time())}
            cooldown = {"limited": 3600, "offline": 15, "error": 60}
            self.next_check = time.monotonic() + cooldown.get(result["state"], 300)

    def diagnostics(self, packages, cipher):
        db = self.gw.db
        remote = self.gw.remote
        premium = getattr(remote, "premium", None)
        files, blocks = db.execute(
            "SELECT count(DISTINCT key),count(*) FROM td_parts INDEXED BY spool WHERE local IS NOT NULL"
        ).fetchone()
        wait = int(meta(db, "wait_until", 0)) > time.time()
        mode = meta(db, "mode", "standard")
        client = getattr(remote, "client", None)
        connected = client is not None and client.is_connected()
        sync = "ok"
        if meta(db, "index_sync", "1") != "1":
            sync = "disabled"
        elif meta(db, "index_error"):
            sync = "failed"
        elif not meta(db, "index_digest") or meta(db, "index_dirty"):
            sync = "waiting"
        # Lista cerrada de valores permitidos en el diagnóstico exportable.
        return {
            "version": __version__,
            "cloudreve": FRONTEND["version"],
            "commit": revision() if self.install == "git" else None,
            "installation": self.install,
            "uptime": int(time.monotonic() - self.boot),
            "service": "active",
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "sqlcipher": cipher,
            "telethon": packages.get("Telethon", {}).get("version"),
            "cryptg": packages.get("cryptg", {}).get("version"),
            "telegram": "connected" if connected else "offlineTelegram",
            "account": ("Premium" if premium else "free")
            if isinstance(premium, bool)
            else None,
            "queue": "paused" if wait else "waiting" if blocks else "ok",
            "pendingFiles": files,
            "pendingBlocks": blocks,
            "protection": mode if mode in ("standard", "enhanced", "maximum") else None,
            "sync": sync,
            "last": int(meta(db, "index_time", 0)),
            **self.gw.integrity.settings(),
        }

    async def handle(self, req):
        if req.method == "PUT":
            if not req.content_length or req.content_length > 128:
                raise web.HTTPBadRequest()
            data = await req.json()
            if (
                not isinstance(data, dict)
                or set(data) != {"auto_update"}
                or type(data["auto_update"]) is not bool
            ):
                raise ValueError("Ajuste de actualización no válido")
            with self.gw.db:
                set_meta(self.gw.db, "auto_update", int(data["auto_update"]))
            if self.automatic:
                await self.start()
            else:
                await self.close()
        elif req.method == "POST":
            await self.check()
        elif "license" in req.query:
            path = LICENSES[req.query["license"]]
            return {"text": await asyncio.to_thread(path.read_text, encoding="utf-8")}
        packages, cipher = await asyncio.to_thread(components)
        return {
            "diagnostics": self.diagnostics(packages, cipher),
            "automatic": self.automatic,
            "update": self.update,
            "channel": channel(),
            "links": LINKS,
            "author": OWNER,
            "packages": packages,
        }
