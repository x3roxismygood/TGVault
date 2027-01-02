import asyncio
import json
import os
import re
import tempfile
import unicodedata
from contextlib import closing
from pathlib import Path

from aiohttp import web
from telethon import types

from .backup import (
    HEADER,
    SQLITE,
    TRAILER,
    decrypt_index,
    empty_index,
    file_hash,
    index_marker,
    install_index,
    recovery_header,
    sealed_header,
)
from .catalog import DB_NAME, OLD_DB, meta, set_meta
from .database import connect

DEFAULT = DB_NAME + ".tgv"
IDENTIFIER = re.compile("[0-9a-f]{32}")


def filename(name):
    if not isinstance(name, str) or len(name) > 256:
        raise ValueError("Nombre de base de datos no válido")
    name = unicodedata.normalize("NFC", name).strip()
    name = re.sub(r"(?i)(?:\.db\.tgv|\.tgv|\.db)+$", "", name).strip()
    if (
        not name
        or name.startswith(".")
        or name.endswith(".")
        or len(name.encode()) > 240
        or re.search(r'[\\/:*?"<>|]', name)
        or any(unicodedata.category(c).startswith("C") for c in name)
        or re.fullmatch(
            r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])", name.split(".")[0].strip()
        )
    ):
        raise ValueError("Nombre de base de datos no válido")
    return name + ".db.tgv"


def compatible(msg, owner):
    if (
        not msg
        or msg.chat_id != owner
        or not msg.document
        or not index_marker(msg.raw_text)
    ):
        return False
    name = msg.file.name
    if name == OLD_DB + ".tgv":
        return True
    try:
        return filename(name) == name
    except ValueError:
        return False


async def discover(client, owner):
    messages = await client.get_messages(
        "me", search="TGVault", filter=types.InputMessagesFilterDocument, limit=None
    )
    return sorted(
        (msg for msg in messages if compatible(msg, owner)),
        key=lambda m: (m.edit_date or m.date, m.id),
        reverse=True,
    )


def describe(msg):
    return {
        "name": msg.file.name,
        "id": index_marker(msg.raw_text),
        "message": msg.id,
        "document": str(msg.document.id),
        "size": msg.document.size,
        "time": int((msg.edit_date or msg.date).timestamp()),
    }


def remember(db, msg):
    with db:
        name = msg.file.name
        set_meta(db, "index_name", DEFAULT if name == OLD_DB + ".tgv" else name)
        set_meta(db, "index_remote_name", name)
        set_meta(db, "index_size", msg.document.size)
        if isinstance(getattr(msg.document, "id", None), int):
            set_meta(db, "index_document", msg.document.id)


async def unchanged(client, owner, record):
    msg = await client.get_messages("me", ids=record["message"])
    if not compatible(msg, owner) or describe(msg) != record:
        raise ValueError("Ha cambiado la copia de Telegram. Vuelve a buscarla")
    return msg


async def confirm_saved(client, owner, db):
    msg = await client.get_messages("me", ids=int(meta(db, "index_message")))
    if (
        not compatible(msg, owner)
        or index_marker(msg.raw_text) != meta(db, "index_id")
        or str(msg.document.id) != meta(db, "index_document")
        or msg.file.name != meta(db, "index_name")
        or str(msg.document.size) != meta(db, "index_size")
    ):
        raise ValueError("No se pudo confirmar la copia nueva")


async def recovery_body(req, archive):
    # Las copias cifradas antiguas podían ocupar más de un bloque.
    limit = archive.stat().st_size
    with archive.open("rb") as stream:
        if limit >= len(TRAILER):
            stream.seek(-len(TRAILER), 2)
            if stream.read() == TRAILER:
                limit = 80
    if not req.content_length or req.content_length > limit:
        raise web.HTTPBadRequest()
    return await req.content.readexactly(req.content_length)


async def remove(client, owner, record, active):
    if (
        str(owner) != meta(active, "owner")
        or record["id"] == meta(active, "index_id")
        or str(record["message"]) == meta(active, "index_message")
    ):
        raise ValueError("No se puede eliminar la base activa")
    msg = await unchanged(client, owner, record)
    if (
        referenced_elsewhere(active, msg.id)
        or active.execute(
            "SELECT 1 FROM td_parts WHERE message=? LIMIT 1", (msg.id,)
        ).fetchone()
    ):
        raise ValueError("El mensaje está en uso")
    await client.delete_messages("me", [msg.id])


def referenced_elsewhere(db, message):
    root = db.path.parent
    home = root.parent.parent if root.parent.name == "catalogs" else root.parent
    if root.name != "instance" and root.parent.name != "catalogs":
        return False
    for other, _ in local_roots(home, meta(db, "owner")):
        if other == root:
            continue
        with closing(connect(other / DB_NAME, readonly=True)) as catalog:
            if catalog.execute(
                "SELECT 1 FROM td_parts WHERE message=? LIMIT 1", (message,)
            ).fetchone():
                return True
    return False


async def download(root, db, client, msg, progress=None):
    if not compatible(msg, int(meta(db, "owner"))) or not empty_index(db, bound=True):
        raise ValueError("La base seleccionada no corresponde a esta instalación")
    archive = root / "restore.tgv"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        target = Path(tmp) / "download"
        await client.download_media(msg, file=str(target), progress_callback=progress)
        if target.stat().st_size != msg.document.size:
            raise ValueError("Descarga de la base de datos incompleta")
        digest = await asyncio.to_thread(file_hash, target)
        with target.open("rb") as f:
            standard = f.read(len(SQLITE)) == SQLITE
        if standard:
            install_index(root, db, target, None, msg, digest)
        else:
            header, _ = await asyncio.to_thread(recovery_header, target)
            if not sealed_header(header) and not header.startswith(HEADER):
                raise ValueError("Formato de copia desconocido")
            target.replace(archive)
            with db:
                set_meta(
                    db,
                    "restore_pending",
                    json.dumps(
                        [
                            msg.id,
                            msg.raw_text,
                            int((msg.edit_date or msg.date).timestamp()),
                            digest,
                        ]
                    ),
                )
        remember(db, msg)
    return standard


def unlock(root, db, msg, body):
    pending = json.loads(meta(db, "restore_pending"))
    archive = root / "restore.tgv"
    if (
        not body.startswith(b"TGVault restore\n")
        or len(body) < 48
        or file_hash(archive) != pending[3]
    ):
        raise ValueError("Copia incorrecta")
    header, length = recovery_header(archive)
    sealed = sealed_header(header)
    clear = body[16:]
    key = (
        None
        if sealed and (len(clear) == 64 if length else clear.startswith(SQLITE))
        else clear[:32]
    )
    plain = (
        (clear if key is None else clear[32:]) if sealed else decrypt_index(header, key)
    )
    install_index(
        root,
        db,
        plain,
        key,
        msg,
        pending[3],
        sealed=sealed,
        archive=archive,
        length=length,
    )
    archive.unlink(missing_ok=True)


def active_root(home):
    pointer = home / "active"
    if not pointer.exists():
        return home / "instance"
    marker = pointer.read_text(encoding="ascii")
    if not IDENTIFIER.fullmatch(marker):
        raise ValueError("La selección de la base de datos no es válida")
    root = home / "catalogs" / marker
    if (
        root.parent.is_symlink()
        or root.is_symlink()
        or (root / DB_NAME).is_symlink()
        or not (root / DB_NAME).is_file()
    ):
        raise ValueError("No se encuentra la base activa. Revisa el almacenamiento")
    return root


def activate(home, root):
    pointer = home / "active"
    if root == home / "instance":
        pointer.unlink(missing_ok=True)
        return
    if root.parent != home / "catalogs" or not IDENTIFIER.fullmatch(root.name):
        raise ValueError("Ruta de base de datos incorrecta")
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as file:
        file.write(root.name.encode("ascii"))
        file.flush()
        os.fsync(file.fileno())
    os.replace(file.name, pointer)


def local_roots(home, owner):
    candidates = [home / "instance"]
    directory = home / "catalogs"
    if directory.is_symlink():
        raise ValueError("Directorio de bases de datos incorrecto")
    if directory.exists():
        candidates.extend(
            p for p in directory.iterdir() if IDENTIFIER.fullmatch(p.name)
        )
    for root in candidates:
        path = root / DB_NAME
        if not path.is_file() or root.is_symlink() or path.is_symlink():
            continue
        with closing(connect(path, readonly=True)) as db:
            marker = meta(db, "index_id")
            if marker and meta(db, "owner") == str(owner):
                if root != home / "instance" and root.name != marker:
                    raise ValueError("El identificador de la base local no coincide")
                yield (
                    root,
                    {
                        "id": marker,
                        "name": meta(db, "index_name", DEFAULT),
                        "mode": meta(db, "mode"),
                        "time": int(meta(db, "index_time", 0)),
                        "message": int(meta(db, "index_message", 0)),
                        "size": int(meta(db, "index_size", 0)),
                    },
                )
