"""Translate the file explorer's URI and JSON formats to local SQLite operations."""

import base64
import json
import mimetypes
import time
import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .catalog import (
    BLOCK,
    LEGACY_SCHEME,
    NODES,
    ROOT,
    TRASH,
    canonical_uri,
    check_name,
    child,
    create,
    meta,
    move,
    node,
    set_meta,
    unique,
)
from .database import INTEGRITY_ERRORS
from .gateway import DamagedPart, sha
from .privacy import CONTEXT, context
from .privacy import overhead as frame_size


def flags(*bits):
    return base64.b64encode(sum(1 << b for b in bits).to_bytes(4, "little")).decode()


CAP = flags(0, 1, 6, 7, 8, 9, 14, 16, 19, 23)
BIN_CAP = flags(7, 9, 14, 17, 19, 23)
POLICY = {
    "id": "telegram",
    "type": "local",
    "name": "Telegram",
    "max_size": 0,
    "chunk_concurrency": 1,
}
EXTS = {
    "image": "jpg jpeg png gif bmp webp avif",
    "pdf": "pdf",
    "video": "mp4 webm mov m4v",
    "music": "mp3 ogg m4a wav flac",
    "monaco": "txt json js css py log xml yaml yml md",
}
ICONS = {"music": "audio", "monaco": "text"}
VIEWERS = [
    {
        "type": "builtin",
        "id": k,
        "display_name": {
            "image": "fileManager.imageViewer",
            "pdf": "fileManager.pdfViewer",
            "music": "fileManager.musicPlayer",
            "video": "tgvault.video",
            "monaco": "fileManager.monacoEditor",
        }[k],
        "exts": v.split(),
        "icon": "",
    }
    for k, v in EXTS.items()
]


def timestamp(value):
    return datetime.fromtimestamp(value or 0, UTC).isoformat()


URI_SCHEMES = ("tgvault", LEGACY_SCHEME, "telegramdrive")


def client_scheme(uri):
    # A cached frontend validates every tree entry against its own URI prefix.
    scheme = urlsplit(uri).scheme
    return scheme if scheme in URI_SCHEMES else "tgvault"


def parts(uri):
    u = urlsplit(uri)
    if u.scheme not in URI_SCHEMES or u.hostname not in ("my", "trash"):
        raise ValueError("Ruta no disponible")
    path = [unquote(p) for p in u.path.split("/") if p]
    for name in path:
        check_name(name)
    return (ROOT if u.hostname == "my" else TRASH), path


def resolve(db, uri, *, parent=False, create_dirs=False):
    item, names = parts(uri)
    if parent and (not names or item != ROOT):
        raise ValueError("Ruta de destino no válida")
    for name in names[:-1] if parent else names:
        entry = child(db, item, name)
        if not entry and create_dirs:
            entry = create(db, item, name)
        if not entry:
            raise ValueError("No se encuentra la ruta")
        item = entry["id"]
    if parent:
        if not node(db, item)["folder"]:
            raise ValueError("Destino incorrecto")
        return item, names[-1]
    return item


def uri_for(db, item, scheme="tgvault", *, known=None, paths=None):
    if paths is None:
        paths = {ROOT: f"{scheme}://my/", TRASH: f"{scheme}://trash/"}
    trail = []
    while item not in paths:
        row = known[item] if known is not None else node(db, item)
        trail.append(row)
        item = row["parent"]
    path = paths[item]
    for row in reversed(trail):
        path = path.rstrip("/") + "/" + quote(row["name"], safe="")
        paths[row["id"]] = path
    return path


def live_folder(db, item, *, known=None):
    seen = set()
    while item != ROOT:
        if item == TRASH or item in seen:
            return False
        seen.add(item)
        if known is not None:
            if item not in known or not known[item]["folder"]:
                return False
            item = known[item]["parent"]
            continue
        row = db.execute(
            "SELECT parent FROM entries WHERE id=? AND folder=1",
            (item,),
        ).fetchone()
        if not row:
            return False
        item = row[0]
    return True


def original_paths(db, rows, scheme):
    parents = {r["old_parent"] for r in rows if r["old_name"]}
    paths = {ROOT: f"{scheme}://my/"}
    if parents - {ROOT}:
        sql = (
            """WITH RECURSIVE ancestors(id) AS (
            SELECT parent FROM td_trash
            UNION SELECT f.parent FROM entries f JOIN ancestors a ON f.id=a.id
            WHERE f.id NOT IN ('0','trash')
        ) """
            + NODES
            + "JOIN ancestors a ON f.id=a.id"
        )
        known = {r["id"]: r for r in db.execute(sql)}
        for parent in parents:
            if live_folder(db, parent, known=known):
                uri_for(db, parent, scheme, known=known, paths=paths)
    return paths


def describe(
    db,
    item,
    extended=False,
    *,
    scheme="tgvault",
    known=None,
    paths=None,
    originals=None,
):
    if item == TRASH:
        return {
            "id": TRASH,
            "type": 1,
            "name": "",
            "capability": BIN_CAP,
            "size": 0,
            "path": f"{scheme}://trash/",
            "created_at": timestamp(0),
            "updated_at": timestamp(0),
        }
    row = known[item] if known is not None else node(db, item)
    uri = uri_for(db, item, scheme, known=known, paths=paths)
    attrs = json.loads(row["attrs"] or "{}")
    if not row["folder"]:
        attrs["thumb:disabled"] = ""
        attrs["tgv:mode"] = row["mode"] or "unknown"
        if row["context"]:
            attrs["tgv:recipient"] = row["context"].split(".")[2]
        else:
            attrs.pop("tgv:recipient", None)
    if row["old_name"]:
        parent = row["old_parent"]
        if originals is not None:
            base = originals.get(parent, originals[ROOT])
        else:
            base = uri_for(db, parent if live_folder(db, parent) else ROOT, scheme)
        attrs["sys:restore_uri"] = (
            base.rstrip("/") + "/" + quote(row["old_name"], safe="")
        )
    result = {
        "id": item,
        "name": row["name"],
        "type": int(row["folder"]),
        "size": row["size"] or 0,
        "created_at": timestamp(row["created"]),
        "updated_at": timestamp(row["updated"] or row["created"]),
        "path": uri,
        "capability": BIN_CAP if uri.startswith(f"{scheme}://trash/") else CAP,
        "owned": True,
        "metadata": attrs,
    }
    if row["source"]:
        result["primary_entity"] = row["source"].split("/")[-1]
    if extended:
        if row["folder"]:
            result["size"] = db.execute(
                TREE
                + "SELECT coalesce(sum(size),0) FROM entries JOIN tree USING(id) WHERE NOT folder",
                (item,),
            ).fetchone()[0]
        info = {
            "storage_used": result["size"],
            "storage_policy": POLICY,
            "entities": [],
        }
        if row["source"]:
            info["entities"].append(
                {
                    "id": result["primary_entity"],
                    "type": 0,
                    "size": result["size"],
                    "created_at": result["updated_at"],
                    "storage_policy": POLICY,
                }
            )
        result["extended_info"] = info
    return result


TREE = """WITH RECURSIVE tree(id) AS (
    SELECT id FROM entries WHERE parent=?
    UNION SELECT f.id FROM entries f JOIN tree ON f.parent=tree.id
    ) """


def descendants(db, item):
    return db.execute(TREE + "SELECT id FROM tree", (item,)).fetchall()


def matches(row, query):
    terms = query.get("name", [])
    check = any if "name_op_or" in query else all
    if terms and not check(t.casefold() in row["name"].casefold() for t in terms):
        return False
    if "type" in query and query["type"][0] != ("folder" if row["folder"] else "file"):
        return False
    if "category" in query:
        category = query["category"][0]
        mime = mimetypes.guess_type(row["name"])[0] or ""
        if (
            row["folder"]
            or (
                category == "document"
                and not mime.startswith(("text/", "application/"))
            )
            or (category != "document" and not mime.startswith(category + "/"))
        ):
            return False
    for name in ("size", "created", "updated"):
        val = row[name] or 0
        if name + "_gte" in query and val < int(query[name + "_gte"][0]):
            return False
        if name + "_lte" in query and val > int(query[name + "_lte"][0]):
            return False
    return True


def listing(db, params):
    uri = params.get("uri", "tgvault://my/")
    folder = resolve(db, uri)
    query = parse_qs(urlsplit(uri).query, keep_blank_values=True)
    sql = (
        TREE + NODES + "JOIN tree ON tree.id=f.id"
        if query
        else NODES + "WHERE f.parent=?"
    )
    known = {r["id"]: r for r in db.execute(sql, (folder,))}
    rows = [r for r in known.values() if not query or matches(r, query)]
    order = {
        "name": "name",
        "size": "size",
        "created_at": "created",
        "updated_at": "updated",
    }
    field = order.get(params.get("order_by"), "name")
    rows.sort(
        key=lambda r: r[field].casefold() if field == "name" else r[field] or 0,
        reverse=params.get("order_direction") == "desc",
    )
    rows.sort(key=lambda r: not r["folder"])
    page = max(0, int(params.get("page", 0)))
    limit = min(1000, max(1, int(params.get("page_size") or 100)))
    scheme = client_scheme(uri)
    parent = describe(db, folder, scheme=scheme)
    paths = {folder: parent["path"]}
    visible = rows[page * limit : (page + 1) * limit]
    originals = original_paths(db, visible, scheme)
    return {
        "files": [
            describe(
                db,
                r["id"],
                scheme=scheme,
                known=known,
                paths=paths,
                originals=originals,
            )
            for r in visible
        ],
        "parent": parent,
        "storage_policy": POLICY,
        "props": {
            "capability": parent["capability"],
            "max_page_size": 1000,
            "order_by_options": list(order),
            "order_direction_options": ["asc", "desc"],
        },
        "pagination": {"page": page, "page_size": limit, "total_items": len(rows)},
    }


UPLOAD_IDLE = 300


def create_session(db, body, recipient="", *, client=None, receiving=()):
    size = body["size"]
    # File.size y los desplazamientos de Blob.slice son Number en el navegador.
    if type(size) is not int or not 0 <= size <= 2**53 - 1:
        raise ValueError("Tamaño fuera de límites")
    with db:
        parent, name = resolve(db, body["uri"], parent=True, create_dirs=True)
        if child(db, parent, name):
            raise ValueError("Ya existe ese archivo")
        previous = db.execute(
            """SELECT p.upload,p.size,c.client,u.touched
            FROM td_pending p JOIN td_uploads u ON u.id=p.upload
            LEFT JOIN td_upload_clients c ON c.upload=p.upload
            WHERE p.parent=? AND p.name=?""",
            (parent, name),
        ).fetchone()
        resume = False
        if previous:
            uid = previous["upload"]
            private = CONTEXT.fullmatch(uid)
            resume = (
                client
                and previous["client"] == client
                and body.get("session_id") == uid
                and previous["size"] == size
                and (private[2] if private else "") == recipient
            )
            if resume:
                db.execute(
                    "UPDATE td_uploads SET touched=unixepoch() WHERE id=?", (uid,)
                )
            elif uid in receiving or time.time() - previous["touched"] < UPLOAD_IDLE:
                raise ValueError(
                    "Ya hay una subida activa con ese nombre. Reanúdala o espera cinco minutos de inactividad."
                )
            else:
                db.execute("DELETE FROM td_uploads WHERE id=?", (uid,))
        if not resume:
            uid = (
                context(size, recipient, meta(db, "mode"))
                if recipient
                else str(uuid.uuid4())
            )
            db.execute(
                "INSERT INTO td_uploads VALUES(?,?,unixepoch())",
                (uid, "data/" + uuid.uuid4().hex),
            )
            db.execute(
                "INSERT INTO td_pending VALUES(?,?,?,?)", (uid, parent, name, size)
            )
            if client:
                db.execute("INSERT INTO td_upload_clients VALUES(?,?)", (uid, client))
    return {
        "uri": body["uri"],
        "session_id": uid,
        "chunk_size": BLOCK,
        "storage_policy": POLICY,
        "expires": int(time.time()) + 86400,
        "upload_urls": [],
    }


def part_length(size, index):
    if type(index) is not int or not 0 <= index < max(1, (size + BLOCK - 1) // BLOCK):
        raise ValueError("Número de bloque incorrecto")
    return min(BLOCK, size - index * BLOCK)


async def upload(gw, uid, index, body, sealed=False):
    if type(index) is not int or not 0 <= index < 2**53:
        raise ValueError("Número de bloque incorrecto")
    db = gw.db
    row = db.execute(
        "SELECT * FROM td_uploads u JOIN td_pending p ON p.upload=u.id WHERE u.id=?",
        (uid,),
    ).fetchone()
    private = CONTEXT.fullmatch(uid)
    if not row:
        receipt = db.execute(
            """SELECT p.size,p.digest FROM td_receipts r JOIN td_parts p
            ON p.key=r.key AND p.num=r.num
            WHERE r.upload=? AND r.num=? AND r.expires>unixepoch()""",
            (uid, index + 1),
        ).fetchone()
        # El navegador genera una trama distinta en cada reintento privado.
        # Solo se confirma la operación previa, sin volver a escribir el bloque.
        if (
            receipt
            and sealed == bool(private)
            and receipt["size"] == len(body)
            and (private or sha(body) == receipt["digest"])
        ):
            return
        raise ValueError("Sesión de subida caducada")
    size = row["size"]
    if bool(private) != sealed or (private and private[2] != meta(db, "recipient", "")):
        raise ValueError("Comprueba la clave de cifrado en Preferencias")
    if private and uid.startswith("v2.") != (meta(db, "mode") == "enhanced"):
        raise ValueError("El modo de seguridad ha cambiado")
    overhead = frame_size(uid) if private else 0
    count = max(1, (size + BLOCK - 1) // BLOCK)
    if len(body) != part_length(size, index) + overhead:
        raise ValueError("Tamaño o número de bloque incorrecto")
    await gw.put(row["key"], uid, index + 1, body)
    progress = db.execute(
        "SELECT received FROM td_progress WHERE key=?", (row["key"],)
    ).fetchone()
    if progress and progress[0] == count:
        try:
            with db:
                if not live_folder(db, row["parent"]):
                    raise ValueError("La carpeta de destino ya no está disponible")
                gw.complete(row["key"], uid, size + count * overhead)
                if private:
                    db.execute(
                        "INSERT INTO td_private VALUES(?,?,?)", (row["key"], uid, size)
                    )
                create(db, row["parent"], row["name"], row["key"], size)
                db.execute(
                    "INSERT INTO td_receipts VALUES(?,?,?,unixepoch()+86400)",
                    (uid, row["key"], index + 1),
                )
        except DamagedPart as exc:
            with db:
                db.execute(
                    "UPDATE td_parts SET error='Corrupt' WHERE key=? AND num=?",
                    (row["key"], exc.num),
                )
            raise
        except (ValueError, *INTEGRITY_ERRORS):
            with db:
                gw.abort(row["key"], uid)
            raise


def erase(gw, item, *, keep=False):
    db = gw.db
    if item in (ROOT, TRASH):
        raise ValueError("Carpeta protegida")
    for current in [i for (i,) in descendants(db, item)] + [item]:
        key = node(db, current)["source"]
        db.execute("DELETE FROM td_metadata WHERE item=?", (current,))
        db.execute("DELETE FROM td_trash WHERE item=?", (current,))
        db.execute("DELETE FROM entries WHERE id=?", (current,))
        if (
            key
            and not db.execute(
                "SELECT 1 FROM entries WHERE source=?", (key,)
            ).fetchone()
        ):
            gw.retire(key, keep=keep)


def duplicate(db, row, target):
    created = create(
        db,
        target,
        unique(db, target, row["name"], folder=row["folder"]),
        row["source"],
        row["size"] or 0,
    )
    if row["folder"]:
        for r in db.execute(NODES + "WHERE f.parent=?", (row["id"],)).fetchall():
            duplicate(db, r, created["id"])


def change(gw, op, body):
    db = gw.db
    if op == "POST file/rename":
        row = node(db, resolve(db, body["uri"]))
        return describe(
            db,
            move(db, row, row["parent"], body["new_name"])["id"],
            scheme=client_scheme(body["uri"]),
        )
    if op == "DELETE file/trash":
        # El árbol real decide qué se elimina. Cada raíz incluye a sus descendientes.
        roots = db.execute("SELECT id FROM entries WHERE parent=?", (TRASH,)).fetchall()
        for (item,) in roots:
            erase(gw, item)
        db.execute("DELETE FROM td_trash")
        return
    if op == "DELETE file/upload":
        result = db.execute(
            "SELECT key FROM td_uploads WHERE id=?", (body["id"],)
        ).fetchone()
        if result:
            gw.abort(result[0], body["id"])
        return
    if op in ("PUT file/pin", "DELETE file/pin"):
        uri = canonical_uri(body["uri"])
        pins = [p for p in json.loads(meta(db, "pins", "[]")) if p["uri"] != uri]
        if op.startswith("PUT"):
            pins.append({"uri": uri, "name": body.get("name")})
        set_meta(db, "pins", json.dumps(pins))
        return
    for uri in body["uris"]:
        item = resolve(db, uri)
        if item in (ROOT, TRASH):
            raise ValueError("Carpeta protegida")
        row = node(db, item)
        if op == "DELETE file":
            if body.get("skip_soft_delete") or parts(uri)[0] == TRASH:
                erase(gw, item, keep=body.get("unlink") is True)
            else:
                db.execute(
                    "INSERT OR REPLACE INTO td_trash VALUES(?,?,?,unixepoch())",
                    (item, row["parent"], row["name"]),
                )
                move(
                    db,
                    row,
                    TRASH,
                    unique(db, TRASH, row["name"], folder=row["folder"]),
                )
        elif op == "POST file/restore":
            target = row["old_parent"]
            if parts(uri)[0] != TRASH or not row["removed"]:
                raise ValueError("No está en la papelera")
            if not live_folder(db, target):
                target = ROOT
            move(
                db,
                row,
                target,
                unique(db, target, row["old_name"], folder=row["folder"]),
            )
            db.execute("DELETE FROM td_trash WHERE item=?", (item,))
        elif op == "POST file/move":
            if parts(body["dst"])[0] == TRASH:
                raise ValueError("Usa Eliminar para enviar a la papelera")
            target = resolve(db, body["dst"])
            if target == item or any(i == target for (i,) in descendants(db, item)):
                raise ValueError("No puedes mover una carpeta dentro de sí misma")
            if body.get("copy"):
                duplicate(db, row, target)
            else:
                move(db, row, target, row["name"])
                db.execute("DELETE FROM td_trash WHERE item=?", (item,))
        elif op == "PATCH file/metadata":
            attrs = json.loads(row["attrs"] or "{}")
            for patch in body["patches"]:
                if patch["key"].startswith("sys:"):
                    raise ValueError("Metadato reservado")
                if patch.get("remove"):
                    attrs.pop(patch["key"], None)
                else:
                    attrs[patch["key"]] = patch.get("value", "")
            db.execute(
                "INSERT OR REPLACE INTO td_metadata VALUES(?,?)",
                (item, json.dumps(attrs)),
            )
