"""T-Drive index. Only initialization writes to Cloudreve's own database."""

import json
import mimetypes
import re
import secrets
import sqlite3
import time
import uuid
from pathlib import Path

DB_NAME = "T-Drive_FileSystem.db"
BLOCK = 32 * 1024**2
ENDPOINT = "http://127.0.0.1:15213"
SCHEMA = """
CREATE TABLE IF NOT EXISTS FSitems (
 Id varchar primary key not null, IdInMessage integer, IsActive integer, ParentId varchar,
 MimeType varchar, Name varchar, IsFolder integer, TimeCreation integer, TimeUpdate integer,
 Size integer, IsSelected integer, Extention varchar, MessageId integer, LocalUrl varchar,
 Icon varchar, Type varchar, ThumbnailUrl varchar, RemoteId varchar, RemoteUniqueId varchar,
 Note varchar, SizeNormal varchar, DateNormal varchar, ExtentionNormal varchar);
CREATE TABLE IF NOT EXISTS td_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS td_map (
 file_id INTEGER PRIMARY KEY, item TEXT NOT NULL UNIQUE, source TEXT,
 original_name TEXT, display_name TEXT);
CREATE TABLE IF NOT EXISTS td_objects (
 key TEXT PRIMARY KEY, size INTEGER NOT NULL, etag TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_parts (
 key TEXT NOT NULL, num INTEGER NOT NULL, size INTEGER NOT NULL, digest TEXT,
 local TEXT, message INTEGER, document INTEGER, legacy INTEGER DEFAULT 0,
 attempts INTEGER DEFAULT 0, retry INTEGER DEFAULT 0, error TEXT,
 PRIMARY KEY(key,num));
CREATE TABLE IF NOT EXISTS td_uploads (
 id TEXT PRIMARY KEY, key TEXT NOT NULL, touched INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_staging (
 upload TEXT NOT NULL, num INTEGER NOT NULL, size INTEGER NOT NULL,
 digest TEXT NOT NULL, local TEXT NOT NULL, etag TEXT NOT NULL,
 PRIMARY KEY(upload,num));
CREATE TABLE IF NOT EXISTS td_retired (
 message INTEGER PRIMARY KEY, document INTEGER NOT NULL, removed INTEGER NOT NULL);
"""


def open_db(root):
    db = sqlite3.connect(root / DB_NAME, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    db.execute("ATTACH DATABASE ? AS cr", (str(root / "data/cloudreve.db"),))
    return db


def meta(db, name, default=None):
    row = db.execute("SELECT value FROM td_meta WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def set_meta(db, name, value):
    db.execute("INSERT OR REPLACE INTO td_meta VALUES (?,?)", (name, str(value)))


def copy_index(source: Path, root: Path):
    target = root / DB_NAME
    if target.exists():
        raise ValueError("Ya existe el índice de destino")
    with sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True) as src:
        if src.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("El índice de origen está dañado")
        if src.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='trigger' OR name LIKE 'td_%'"
        ).fetchone()[0]:
            raise ValueError(
                "Para restaurar TelegramDrive se necesita el directorio completo"
            )
        src.execute(
            "SELECT Id, ParentId, Name, MessageId, IsFolder FROM FSitems LIMIT 0"
        )
        out = sqlite3.connect(target)
        try:
            src.backup(out)
        finally:
            out.close()
    src.close()


def configure(db, site):
    """Run offline, once, against a fresh 4.20.0 installation."""
    if (
        meta(db, "initialized")
        or db.execute("SELECT count(*) FROM cr.entities").fetchone()[0]
    ):
        raise ValueError("Se necesita una instalación nueva")
    (root_id,) = db.execute(
        "SELECT id FROM cr.files WHERE owner_id=1 AND file_children IS NULL AND name=''"
    ).fetchone()
    settings = {
        "region": "us-east-1",
        "s3_path_style": True,
        "internal_proxy": True,
        "relay": True,
        "chunk_size": BLOCK,
        "s3_delete_batch_size": 1,
    }
    with db:
        db.execute(
            """UPDATE cr.storage_policies SET name='Telegram',type='s3',server=?,
            bucket_name='drive',is_private=1,access_key='tdrive',secret_key=?,
            dir_name_rule='data',file_name_rule='{randomkey16}{randomkey16}',
            max_size=?,settings=? WHERE id=1""",
            (ENDPOINT, secrets.token_hex(32), BLOCK * 10000, json.dumps(settings)),
        )
        db.execute("UPDATE cr.groups SET max_storage=? WHERE id=1", (2**60,))
        for name, value in {
            "register_enabled": "0",
            "siteName": "TelegramDrive",
            "siteTitle": "Archivos privados",
            "siteURL": site,
        }.items():
            db.execute(
                """INSERT INTO cr.settings(created_at,updated_at,name,value)
                VALUES(CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,?,?)
                ON CONFLICT(name) DO UPDATE SET value=excluded.value""",
                (name, value),
            )
        for item, parent, name in [
            ("-1", "-2", "Search"),
            ("0", "-1", "Home"),
            ("1", "-1", "New documents"),
        ]:
            db.execute(
                """INSERT OR IGNORE INTO FSitems
                (Id,ParentId,Name,IsFolder,IsActive,Size,MessageId,TimeCreation,TimeUpdate)
                VALUES(?,?,?,1,0,0,0,unixepoch(),unixepoch())""",
                (item, parent, name),
            )
        db.execute("INSERT INTO td_map(file_id,item) VALUES(?, '0')", (root_id,))
        import_tree(db, root_id)
        set_meta(db, "initialized", 1)


def import_tree(db, root_id):
    parents = {"0": root_id, "-1": root_id}
    pending = list(
        db.execute("SELECT * FROM FSitems WHERE Id NOT IN ('-1','0') ORDER BY Id")
    )
    total = 0
    while pending:
        before = len(pending)
        deferred = []
        for row in pending:
            if row["ParentId"] not in parents:
                deferred.append(row)
                continue
            parent = parents[row["ParentId"]]
            item = row["Id"]
            base = (
                re.sub(r"[/\\\x00-\x1f]", "_", row["Name"] or "").strip(" .")
                or "Sin nombre"
            )
            name = base
            i = 1
            while db.execute(
                "SELECT 1 FROM cr.files WHERE file_children=? AND name=?",
                (parent, name),
            ).fetchone():
                i += 1
                name = f"{Path(base).stem} ({i}){Path(base).suffix}"
            folder = bool(row["IsFolder"])
            size = row["Size"] or 0
            created = row["TimeCreation"] or int(time.time())
            updated = row["TimeUpdate"] or created
            fid = db.execute(
                """INSERT INTO cr.files
                (created_at,updated_at,type,name,size,file_children,owner_id)
                VALUES(datetime(?,'unixepoch'),datetime(?,'unixepoch'),?,?,?,?,1)""",
                (created, updated, int(folder), name, size, parent),
            ).lastrowid
            key = None
            if folder:
                parents[item] = fid
            else:
                message = row["MessageId"] or 0
                if message <= 0 or message % (1 << 20) or size < 0:
                    raise ValueError("Referencia de T-Drive inválida")
                key = "legacy/" + uuid.uuid4().hex
                db.execute(
                    "INSERT INTO td_objects VALUES(?,?,?,?)",
                    (key, size, uuid.uuid4().hex, created),
                )
                db.execute(
                    "INSERT INTO td_parts(key,num,size,message,legacy) VALUES(?,1,?,?,1)",
                    (key, size, message >> 20),
                )
                eid = db.execute(
                    """INSERT INTO cr.entities
                    (created_at,updated_at,type,source,size,storage_policy_entities,created_by)
                    VALUES(datetime(?,'unixepoch'),datetime(?,'unixepoch'),0,?,?,1,1)""",
                    (created, updated, key, size),
                ).lastrowid
                db.execute("INSERT INTO cr.file_entities VALUES(?,?)", (fid, eid))
                db.execute(
                    "UPDATE cr.files SET primary_entity=? WHERE id=?", (eid, fid)
                )
                total += size
            db.execute(
                "INSERT INTO td_map VALUES(?,?,?,?,?)",
                (fid, item, key, row["Name"], name),
            )
        if before == len(deferred):
            raise ValueError("Hay carpetas cíclicas o sin padre en FSitems")
        pending = deferred
    db.execute("UPDATE cr.users SET storage=storage+? WHERE id=1", (total,))


def sync(db):
    """Reflect the owner's live tree, including versions, moves, copies and trash."""
    rows = db.execute("""SELECT f.id,f.name,f.type,f.size,f.file_children,e.source,
        m.item,m.original_name,m.display_name,p.message,p.document,p.legacy,
        unixepoch(substr(f.created_at,1,19)) created,unixepoch(substr(f.updated_at,1,19)) updated
        FROM cr.files f LEFT JOIN cr.entities e ON e.id=f.primary_entity
        LEFT JOIN td_map m ON m.file_id=f.id
        LEFT JOIN td_parts p ON p.key=e.source AND p.num=1
        WHERE f.owner_id=1 AND (f.type=1 OR e.upload_session_id IS NULL)""").fetchall()
    ids = {r["id"]: r["item"] or str(uuid.uuid4()) for r in rows}
    if "0" not in ids.values():
        raise ValueError("No se encuentra la raíz de Cloudreve")
    with db:
        for r in rows:
            if r["file_children"] not in ids:
                continue
            item, parent = ids[r["id"]], ids[r["file_children"]]
            name = r["original_name"] if r["name"] == r["display_name"] else r["name"]
            ext = Path(name).suffix.lstrip(".")
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            msg = (r["message"] or 0) << 20
            db.execute(
                """INSERT INTO td_map VALUES(?,?,?,?,?)
                ON CONFLICT(file_id) DO UPDATE SET source=excluded.source
                WHERE source IS NOT excluded.source""",
                (r["id"], item, r["source"], None, None),
            )
            db.execute(
                """INSERT INTO FSitems
                (Id,ParentId,Name,IsFolder,Size,TimeCreation,TimeUpdate,IsActive,
                 Extention,MimeType,MessageId,RemoteId)
                VALUES(?,?,?,?,?,?,?,0,?,?,?,?)
                ON CONFLICT(Id) DO UPDATE SET ParentId=excluded.ParentId,Name=excluded.Name,
                TimeUpdate=excluded.TimeUpdate,Size=excluded.Size,Extention=excluded.Extention,
                MimeType=excluded.MimeType,MessageId=excluded.MessageId,
                RemoteId=CASE WHEN MessageId=excluded.MessageId THEN RemoteId ELSE excluded.RemoteId END,
                RemoteUniqueId=CASE WHEN MessageId=excluded.MessageId THEN RemoteUniqueId ELSE NULL END,
                IdInMessage=CASE WHEN MessageId=excluded.MessageId THEN IdInMessage ELSE NULL END
                WHERE ParentId IS NOT excluded.ParentId OR Name IS NOT excluded.Name
                OR Size IS NOT excluded.Size OR coalesce(MessageId,0) != excluded.MessageId""",
                (
                    item,
                    parent,
                    name,
                    r["type"],
                    r["size"],
                    r["created"],
                    r["updated"],
                    ext,
                    mime,
                    msg,
                    r["document"],
                ),
            )
        db.execute("""DELETE FROM FSitems WHERE Id IN
            (SELECT item FROM td_map WHERE file_id NOT IN (SELECT id FROM cr.files))""")
        db.execute("DELETE FROM td_map WHERE file_id NOT IN (SELECT id FROM cr.files)")
