"""Catálogo de archivos de TGVault."""

import json
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

from .database import Database

DB_NAME = "tgvault.db"
OLD_DB = "T-Drive_FileSystem.db"
BLOCK = 32 * 1024**2
LEGACY_SCHEME = "cloudreve"

# Las copias anteriores sin cifrar se validan contra su esquema exacto.
OLD_TABLES = """
CREATE TABLE IF NOT EXISTS FSitems (
 Id varchar primary key not null, IdInMessage integer, IsActive integer, ParentId varchar,
 MimeType varchar, Name varchar, IsFolder integer, TimeCreation integer, TimeUpdate integer,
 Size integer, IsSelected integer, Extention varchar, MessageId integer, LocalUrl varchar,
 Icon varchar, Type varchar, ThumbnailUrl varchar, RemoteId varchar, RemoteUniqueId varchar,
 Note varchar, SizeNormal varchar, DateNormal varchar, ExtentionNormal varchar);
CREATE TABLE IF NOT EXISTS td_map (
 file_id INTEGER PRIMARY KEY, item TEXT NOT NULL UNIQUE, source TEXT,
 original_name TEXT, display_name TEXT);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
 id TEXT PRIMARY KEY NOT NULL, parent TEXT, name TEXT NOT NULL,
 folder INTEGER NOT NULL CHECK(folder IN (0,1)), size INTEGER NOT NULL DEFAULT 0,
 created INTEGER, updated INTEGER, source TEXT, original_name TEXT, note TEXT,
 UNIQUE(parent,name));
CREATE INDEX IF NOT EXISTS entries_source ON entries(source);
CREATE TABLE IF NOT EXISTS td_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS td_sessions (access TEXT PRIMARY KEY,refresh TEXT UNIQUE,deadline INTEGER,expires INTEGER);
CREATE TABLE IF NOT EXISTS td_session_ids (
 access TEXT PRIMARY KEY REFERENCES td_sessions(access) ON UPDATE CASCADE ON DELETE CASCADE,
 sid TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS td_trash (item TEXT PRIMARY KEY, parent TEXT, name TEXT, removed INTEGER);
CREATE TABLE IF NOT EXISTS td_metadata (item TEXT PRIMARY KEY, attrs TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS td_pending (upload TEXT PRIMARY KEY REFERENCES td_uploads(id) ON DELETE CASCADE,
 parent TEXT NOT NULL,name TEXT NOT NULL,size INTEGER, UNIQUE(parent,name));
CREATE TABLE IF NOT EXISTS td_objects (
 key TEXT PRIMARY KEY, size INTEGER NOT NULL, etag TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_formats (
 key TEXT PRIMARY KEY REFERENCES td_objects(key) ON DELETE CASCADE,
 mode TEXT NOT NULL, generation TEXT);
CREATE TABLE IF NOT EXISTS td_keys (
 generation TEXT PRIMARY KEY, wrapped BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS td_codes (digest TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS td_logins (
 sid TEXT PRIMARY KEY, started INTEGER NOT NULL, seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_receipts (
 upload TEXT PRIMARY KEY, key TEXT NOT NULL REFERENCES td_objects(key) ON DELETE CASCADE,
 num INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_private (
 key TEXT PRIMARY KEY REFERENCES td_objects(key) ON DELETE CASCADE,
 context TEXT NOT NULL, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_parts (
 key TEXT NOT NULL, num INTEGER NOT NULL, size INTEGER NOT NULL, digest TEXT,
 local TEXT, message INTEGER, document INTEGER, legacy INTEGER DEFAULT 0,
 attempts INTEGER DEFAULT 0, retry INTEGER DEFAULT 0, error TEXT,
 PRIMARY KEY(key,num));
CREATE TABLE IF NOT EXISTS td_uploads (
 id TEXT PRIMARY KEY, key TEXT NOT NULL, touched INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_upload_clients (
 upload TEXT PRIMARY KEY REFERENCES td_uploads(id) ON DELETE CASCADE,
 client TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS td_staging (
 upload TEXT NOT NULL, num INTEGER NOT NULL, size INTEGER NOT NULL,
 digest TEXT NOT NULL, local TEXT NOT NULL, etag TEXT NOT NULL,
 PRIMARY KEY(upload,num));
CREATE TABLE IF NOT EXISTS td_retired (
 message INTEGER PRIMARY KEY, document INTEGER NOT NULL, removed INTEGER NOT NULL);
"""


# La copia de Telegram conserva el esquema de la versión 1. La cola es local.
UPLOAD_SCHEMA = """
BEGIN IMMEDIATE;
CREATE INDEX IF NOT EXISTS damaged ON td_parts(key,num) WHERE error='Corrupt';
CREATE INDEX IF NOT EXISTS queued ON td_parts(retry) WHERE local IS NOT NULL;
CREATE INDEX IF NOT EXISTS spool ON td_parts(local) WHERE local IS NOT NULL;
CREATE INDEX IF NOT EXISTS messages ON td_parts(message) WHERE message IS NOT NULL;
CREATE INDEX IF NOT EXISTS retired ON td_retired(removed);
CREATE INDEX IF NOT EXISTS uploading ON td_uploads(key);
CREATE INDEX IF NOT EXISTS receipts ON td_receipts(key);
CREATE TABLE IF NOT EXISTS td_progress (
 key TEXT PRIMARY KEY, received INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS td_rotation (
 source TEXT PRIMARY KEY, upload TEXT UNIQUE REFERENCES td_uploads(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS td_discard (local TEXT PRIMARY KEY);
INSERT INTO td_parts(key,num,size,digest,local)
 SELECT u.key,s.num,s.size,s.digest,s.local FROM td_staging s JOIN td_uploads u ON u.id=s.upload;
INSERT OR REPLACE INTO td_progress
 SELECT u.key,count(*) FROM td_uploads u JOIN td_parts p USING(key) GROUP BY u.key;
DELETE FROM td_staging;
CREATE TRIGGER IF NOT EXISTS end_upload AFTER DELETE ON td_uploads
BEGIN
 DELETE FROM td_progress WHERE key=OLD.key;
END;
CREATE TRIGGER IF NOT EXISTS cancel_upload AFTER DELETE ON td_uploads
WHEN NOT EXISTS (SELECT 1 FROM td_objects WHERE key=OLD.key)
BEGIN
 INSERT OR IGNORE INTO td_retired
 SELECT message,document,unixepoch() FROM td_parts
 WHERE key=OLD.key AND message IS NOT NULL;
 INSERT OR IGNORE INTO td_discard
 SELECT local FROM td_parts WHERE key=OLD.key AND local IS NOT NULL;
 DELETE FROM td_parts WHERE key=OLD.key;
END;
PRAGMA user_version=2;
COMMIT;
"""


OUTBOX_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS td_outbox (
 local TEXT PRIMARY KEY, size INTEGER NOT NULL, digest TEXT NOT NULL, started INTEGER NOT NULL);
PRAGMA user_version=3;
COMMIT;
"""


def open_db(root):
    if not (root / DB_NAME).exists() and (root / OLD_DB).is_file():
        copy_index(root / OLD_DB, root, upgrade=True)
    db = Database(root / DB_NAME)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > 3:
        db.close()
        raise ValueError(
            "Esta base de datos necesita una versión más reciente de TGVault"
        )
    db.executescript(SCHEMA)
    if version < 3:
        try:
            if version < 2:
                db.executescript(UPLOAD_SCHEMA)
            db.executescript(OUTBOX_SCHEMA)
        except Exception:
            db.rollback()
            db.close()
            raise
    if meta(db, "initialized") and not meta(db, "mode"):
        with db:
            migrate_formats(db)
    with db:
        email = meta(db, "email")
        if email and not meta(db, "username"):
            set_meta(db, "username", email.partition("@")[0].casefold())
            db.execute("DELETE FROM td_meta WHERE name='email'")
            if meta(db, "mode") in ("standard", "inherited"):
                db.execute("DELETE FROM td_meta WHERE name='index_digest'")
        upgrade_mode(db)
    migrate_sessions(db)
    migrate_pins(db)
    if meta(db, "mode") in ("enhanced", "maximum"):
        db.encrypt()
    db.track_index()
    return db


def upgrade_mode(db):
    if meta(db, "mode") != "inherited":
        return
    if db.execute("SELECT 1 FROM td_uploads LIMIT 1").fetchone():
        raise ValueError("Termina o cancela las subidas pendientes antes de actualizar")
    # Una clave privada anterior sigue siendo obligatoria para cambiar de modo.
    set_meta(db, "mode", "maximum" if meta(db, "recipient") else "standard")
    db.execute("DELETE FROM td_meta WHERE name='index_digest'")


def migrate_formats(db):
    set_meta(db, "mode", "inherited")
    db.execute("""INSERT OR IGNORE INTO td_formats
        SELECT o.key,CASE WHEN p.legacy THEN 'import' ELSE 'inherited' END,
               CASE WHEN NOT p.legacy THEN '' END
        FROM td_objects o JOIN td_parts p ON o.key=p.key AND p.num=1""")


def migrate_sessions(db):
    # La versión anterior inserta cuatro valores sin nombrar las columnas.
    # La FK mantiene el identificador estable al rotar el token de acceso.
    with db:
        db.execute(
            "DELETE FROM td_session_ids WHERE access NOT IN (SELECT access FROM td_sessions)"
        )
        if "sid" in {r[1] for r in db.execute("PRAGMA table_info(td_sessions)")}:
            db.execute("""INSERT INTO td_session_ids(access,sid)
                SELECT access,sid FROM td_sessions WHERE sid IS NOT NULL""")
            db.execute("DROP INDEX IF EXISTS td_sid")
            db.execute("ALTER TABLE td_sessions DROP COLUMN sid")
        db.execute("""INSERT INTO td_session_ids(access,sid)
            SELECT access,hex(randomblob(16)) FROM td_sessions
            WHERE access NOT IN (SELECT access FROM td_session_ids)""")


def canonical_uri(uri):
    return re.sub(
        rf"^(?:{LEGACY_SCHEME}|telegramdrive)://(?=(?:my|trash)(?:[/?#]|$))",
        "tgvault://",
        uri,
    )


def migrate_pins(db):
    """Keep local bookmarks across changes to the explorer's URI scheme."""
    pins = json.loads(meta(db, "pins", "[]"))
    changed = False
    for pin in pins:
        uri = pin.get("uri", "")
        normalized = canonical_uri(uri)
        if normalized != uri:
            pin["uri"] = normalized
            changed = True
    if changed:
        with db:
            set_meta(db, "pins", json.dumps(pins))


def meta(db, name, default=None):
    row = db.execute("SELECT value FROM td_meta WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def set_meta(db, name, value):
    db.execute("INSERT OR REPLACE INTO td_meta VALUES (?,?)", (name, str(value)))


def import_entries(db, schema):
    # La versión anterior separaba el nombre visible del original de T-Drive.
    db.execute(f"""INSERT INTO main.entries
        SELECT f.Id, CASE WHEN f.Id='0' THEN NULL WHEN f.ParentId='-1' THEN '0' ELSE f.ParentId END,
               CASE WHEN f.Id='0' THEN ''
                    WHEN f.Name IS NOT m.original_name AND NOT EXISTS (
                        SELECT 1 FROM {schema}.td_meta WHERE name IN ('password','index_id'))
                    THEN f.Name ELSE coalesce(m.display_name,f.Name) END,
               f.IsFolder, coalesce(f.Size,0), f.TimeCreation, f.TimeUpdate,
               m.source, m.original_name, f.Note
        FROM {schema}.FSitems f JOIN {schema}.td_map m ON m.item=f.Id""")
    count = db.execute("SELECT count(*) FROM main.entries").fetchone()[0]
    files = db.execute(
        f"SELECT count(*) FROM {schema}.FSitems WHERE Id!='-1'"
    ).fetchone()[0]
    mapped = db.execute(f"SELECT count(*) FROM {schema}.td_map").fetchone()[0]
    if not count or count != files or count != mapped:
        raise ValueError("El catálogo anterior está incompleto")


def copy_index(source: Path, root: Path, *, upgrade=False):
    target = root / DB_NAME
    if target.exists():
        raise ValueError("Ya existe la base de datos de destino")
    with (
        closing(
            sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        ) as src,
        tempfile.TemporaryDirectory(dir=root) as tmp,
    ):
        src.row_factory = sqlite3.Row
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("BEGIN")
        if src.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("La base de datos de origen está dañada")
        if src.execute(
            "SELECT 1 FROM sqlite_schema WHERE type IN ('trigger','view')"
        ).fetchone():
            raise ValueError("Esquema de base de datos no admitido")
        previous = src.execute(
            "SELECT 1 FROM sqlite_schema WHERE name LIKE 'td!_%' ESCAPE '!'"
        ).fetchone()
        if previous and not upgrade:
            raise ValueError(
                "Para restaurar TGVault se necesita el directorio completo"
            )
        if not src.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='FSitems'"
        ).fetchone():
            raise ValueError("No es una base de datos de T-Drive")
        staged = Path(tmp) / DB_NAME
        if previous:
            if not meta(src, "initialized"):
                raise ValueError("Instancia anterior incompleta")
            with closing(sqlite3.connect(staged)) as out:
                src.backup(out)
        with closing(open_db(Path(tmp))) as out:
            with out:
                if previous:
                    import_entries(out, "main")
                    out.execute("DROP TABLE td_map")
                    out.execute("DROP TABLE FSitems")
                else:
                    import_tree(out, src)
            if (
                out.execute("PRAGMA foreign_key_check").fetchone()
                or out.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            ):
                raise ValueError("La conversión de la base de datos ha fallado")
        key = Path(tmp) / "local.key"
        if key.exists():
            if (root / "local.key").exists():
                raise ValueError("Ya existe una clave local en el destino")
            key.rename(root / "local.key")
        staged.rename(target)


ROOT = "0"
TRASH = "trash"
NODES = """SELECT f.*,t.parent old_parent,t.name old_name,t.removed,x.attrs,g.mode,v.context
            FROM entries f LEFT JOIN td_trash t ON t.item=f.id
            LEFT JOIN td_metadata x ON x.item=f.id LEFT JOIN td_formats g ON f.source=g.key
            LEFT JOIN td_private v ON f.source=v.key """


def node(db, item):
    row = db.execute(NODES + "WHERE f.id=?", (item,)).fetchone()
    if not row:
        raise ValueError("No se encuentra el archivo")
    return row


def child(db, parent, label):
    return db.execute(
        NODES + "WHERE f.parent=? AND f.name=?", (parent, label)
    ).fetchone()


def numbered(base, folder, index):
    suffix = "" if folder else Path(base).suffix
    stem = base.removesuffix(suffix)
    number = "" if index == 1 else f" ({index})"
    suffix = suffix[: 254 - len(number)]
    return stem[: 255 - len(number) - len(suffix)] + number + suffix


def unique(db, parent, base, *, folder=False):
    index = 1
    name = numbered(base, folder, index)
    while child(db, parent, name):
        index += 1
        name = numbered(base, folder, index)
    return name


def import_tree(db, src):
    columns = {r[1].lower() for r in src.execute("PRAGMA table_info(FSitems)")}
    if not {"id", "parentid", "name", "messageid", "isfolder"} <= columns:
        raise ValueError("Faltan columnas en la base de datos de T-Drive")
    optional = ",".join(
        name if name.lower() in columns else f"NULL AS {name}"
        for name in ("Size", "TimeCreation", "TimeUpdate", "Note")
    )
    pending = list(
        src.execute(
            f"""SELECT CAST(Id AS TEXT) AS Id,CAST(ParentId AS TEXT) AS ParentId,
            Name,MessageId,IsFolder,{optional} FROM FSitems
            WHERE CAST(Id AS TEXT) NOT IN ('-1','0') ORDER BY Id"""
        )
    )
    db.execute("INSERT INTO entries(id,name,folder) VALUES('0','',1)")
    if not any(row["Id"] == "1" for row in pending):
        db.execute(
            "INSERT INTO entries(id,parent,name,folder) VALUES('1','0','Documentos nuevos',1)"
        )
    folders = {row[0] for row in db.execute("SELECT id FROM entries")}
    labels = {tuple(row) for row in db.execute("SELECT parent,name FROM entries")}
    counters = {}
    while pending:
        deferred = []
        for row in pending:
            parent = ROOT if row["ParentId"] == "-1" else row["ParentId"]
            if row["Id"] in (None, "", TRASH) or row["IsFolder"] not in (0, 1):
                raise ValueError("Entrada de T-Drive no válida")
            if parent not in folders:
                deferred.append(row)
                continue
            item = row["Id"]
            base = (
                re.sub(r"[/\\\x00-\x1f]", "_", row["Name"] or "").strip(" .")
                or "Sin nombre"
            )
            identity = (parent, base, row["IsFolder"])
            index = counters.get(identity, 1)
            label = numbered(base, row["IsFolder"], index)
            while (parent, label) in labels:
                index += 1
                label = numbered(base, row["IsFolder"], index)
            counters[identity] = index + 1
            labels.add((parent, label))
            key = None
            if row["IsFolder"]:
                folders.add(item)
            else:
                message = row["MessageId"] or 0
                size = row["Size"] or 0
                if (
                    not isinstance(message, int)
                    or not isinstance(size, int)
                    or message <= 0
                    or message % (1 << 20)
                    or size < 0
                ):
                    raise ValueError("Referencia de T-Drive inválida")
                key = "legacy/" + uuid.uuid4().hex
                db.execute(
                    "INSERT INTO td_objects VALUES(?,?,?,?)",
                    (
                        key,
                        size,
                        uuid.uuid4().hex,
                        row["TimeCreation"] or int(time.time()),
                    ),
                )
                db.execute(
                    "INSERT INTO td_parts(key,num,size,message,legacy) VALUES(?,1,?,?,1)",
                    (key, size, message >> 20),
                )
                db.execute("INSERT INTO td_formats VALUES(?,'import',NULL)", (key,))
            db.execute(
                "INSERT INTO entries VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    item,
                    parent,
                    label,
                    row["IsFolder"],
                    row["Size"] or 0,
                    row["TimeCreation"],
                    row["TimeUpdate"],
                    key,
                    row["Name"],
                    row["Note"],
                ),
            )
        if len(pending) == len(deferred):
            raise ValueError("Hay carpetas cíclicas o sin padre en FSitems")
        pending = deferred


def configure(db, site):
    if meta(db, "initialized"):
        raise ValueError("Ya existe la base de datos")
    with db:
        if not db.execute("SELECT 1 FROM entries").fetchone():
            db.execute("""INSERT INTO entries(id,parent,name,folder,created,updated)
                VALUES('0',NULL,'',1,unixepoch(),unixepoch()),
                      ('1','0','Documentos nuevos',1,unixepoch(),unixepoch())""")
        set_meta(db, "site", site)
        set_meta(db, "initialized", 1)


def check_name(name):
    if (
        not isinstance(name, str)
        or not name.strip(" .")
        or len(name) > 255
        or re.search(r"[/\\\x00-\x1f]", name)
    ):
        raise ValueError("Nombre no válido")


def create(db, parent, name, key=None, size=0):
    check_name(name)
    if not node(db, parent)["folder"] or child(db, parent, name):
        raise ValueError("Destino incorrecto o nombre en uso")
    item = str(uuid.uuid4())
    db.execute(
        """INSERT INTO entries(id,parent,name,folder,size,created,updated,source)
        VALUES(?,?,?,?,?,unixepoch(),unixepoch(),?)""",
        (item, parent, name, int(key is None), size, key),
    )
    return node(db, item)


def move(db, row, parent, name):
    check_name(name)
    if row["id"] in (ROOT, TRASH) or (
        parent != TRASH and not node(db, parent)["folder"]
    ):
        raise ValueError("Destino no válido")
    cursor = parent
    while cursor not in (ROOT, TRASH):
        if cursor == row["id"]:
            raise ValueError("Una carpeta no puede contenerse a sí misma")
        cursor = node(db, cursor)["parent"]
    same = child(db, parent, name)
    if same and same["id"] != row["id"]:
        raise ValueError("Ya existe el nombre de destino")
    db.execute(
        "UPDATE entries SET parent=?,name=?,updated=unixepoch() WHERE id=?",
        (parent, name, row["id"]),
    )
    return node(db, row["id"])
