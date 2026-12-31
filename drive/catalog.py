"""Metadata in the local T-Drive index."""

import json
import mimetypes
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

DB_NAME = "T-Drive_FileSystem.db"
BLOCK = 32 * 1024**2
LEGACY_SCHEME = "cloudreve"

SCHEMA = """
CREATE TABLE IF NOT EXISTS FSitems (
 Id varchar primary key not null, IdInMessage integer, IsActive integer, ParentId varchar,
 MimeType varchar, Name varchar, IsFolder integer, TimeCreation integer, TimeUpdate integer,
 Size integer, IsSelected integer, Extention varchar, MessageId integer, LocalUrl varchar,
 Icon varchar, Type varchar, ThumbnailUrl varchar, RemoteId varchar, RemoteUniqueId varchar,
 Note varchar, SizeNormal varchar, DateNormal varchar, ExtentionNormal varchar);
CREATE TABLE IF NOT EXISTS td_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS td_sessions (access TEXT PRIMARY KEY,refresh TEXT UNIQUE,deadline INTEGER,expires INTEGER);
CREATE TABLE IF NOT EXISTS td_session_ids (
 access TEXT PRIMARY KEY REFERENCES td_sessions(access) ON UPDATE CASCADE ON DELETE CASCADE,
 sid TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS td_map (
 file_id INTEGER PRIMARY KEY, item TEXT NOT NULL UNIQUE, source TEXT,
 original_name TEXT, display_name TEXT);
CREATE TABLE IF NOT EXISTS td_trash (item TEXT PRIMARY KEY, parent TEXT, name TEXT, removed INTEGER);
CREATE TABLE IF NOT EXISTS td_metadata (item TEXT PRIMARY KEY, attrs TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS td_pending (upload TEXT PRIMARY KEY REFERENCES td_uploads(id) ON DELETE CASCADE,
 parent TEXT NOT NULL,name TEXT NOT NULL,size INTEGER, UNIQUE(parent,name));
CREATE INDEX IF NOT EXISTS td_parent ON FSitems(ParentId);
CREATE INDEX IF NOT EXISTS td_source ON td_map(source);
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


def open_db(root):
    db = sqlite3.connect(root / DB_NAME, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.executescript(SCHEMA)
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


def copy_index(source: Path, root: Path):
    target = root / DB_NAME
    if target.exists():
        raise ValueError("Ya existe la base de datos de destino")
    with closing(
        sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    ) as src:
        if src.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("La base de datos de origen está dañada")
        if src.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='trigger' OR name LIKE 'td!_%' ESCAPE '!'"
        ).fetchone()[0]:
            raise ValueError(
                "Para restaurar TGVault se necesita el directorio completo"
            )
        src.execute(
            "SELECT Id, ParentId, Name, MessageId, IsFolder FROM FSitems LIMIT 0"
        )
        with closing(sqlite3.connect(target)) as out:
            src.backup(out)


ROOT = "0"
TRASH = "trash"
NODES = """SELECT f.*,m.source,coalesce(m.display_name,f.Name) label,
            t.parent old_parent,t.name old_name,t.removed,x.attrs,g.mode,v.context
            FROM FSitems f JOIN td_map m ON m.item=f.Id
            LEFT JOIN td_trash t ON t.item=f.Id
            LEFT JOIN td_metadata x ON x.item=f.Id LEFT JOIN td_formats g ON m.source=g.key LEFT JOIN td_private v ON m.source=v.key """


def node(db, item):
    row = db.execute(NODES + "WHERE f.Id=?", (item,)).fetchone()
    if not row:
        raise ValueError("No se encuentra el archivo")
    return row


def child(db, parent, label):
    return db.execute(
        NODES + "WHERE f.ParentId=? AND coalesce(m.display_name,f.Name)=?",
        (parent, label),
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


def mapped(db):
    """Build the UI mapping in one transaction without changing imported names."""
    for item, parent, name in [
        ("-1", "-2", "Search"),
        ("0", "-1", "Home"),
        ("1", "-1", "Documentos nuevos"),
    ]:
        db.execute(
            """INSERT OR IGNORE INTO FSitems
            (Id,ParentId,Name,IsFolder,IsActive,Size,MessageId,TimeCreation,TimeUpdate)
            VALUES(?,?,?,1,0,0,0,unixepoch(),unixepoch())""",
            (item, parent, name),
        )
    db.execute("INSERT INTO td_map(item,display_name) VALUES('0','')")
    folders = {ROOT}
    labels = set()
    counters = {}
    pending = list(
        db.execute("SELECT * FROM FSitems WHERE Id NOT IN ('-1','0') ORDER BY Id")
    )
    while pending:
        deferred = []
        for row in pending:
            parent = ROOT if row["ParentId"] == "-1" else row["ParentId"]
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
            if parent != row["ParentId"]:
                db.execute("UPDATE FSitems SET ParentId=? WHERE Id=?", (parent, item))
            key = None
            if row["IsFolder"]:
                folders.add(item)
            else:
                message = row["MessageId"] or 0
                size = row["Size"] or 0
                if message <= 0 or message % (1 << 20) or size < 0:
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
                "INSERT INTO td_map(item,source,original_name,display_name) VALUES(?,?,?,?)",
                (item, key, row["Name"], label),
            )
        if len(pending) == len(deferred):
            raise ValueError("Hay carpetas cíclicas o sin padre en FSitems")
        pending = deferred


def configure(db, site):
    if meta(db, "initialized"):
        raise ValueError("Ya existe la base de datos")
    with db:
        mapped(db)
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
    if not node(db, parent)["IsFolder"] or child(db, parent, name):
        raise ValueError("Destino incorrecto o nombre en uso")
    item = str(uuid.uuid4())
    db.execute(
        """INSERT INTO FSitems
        (Id,ParentId,Name,IsFolder,Size,TimeCreation,TimeUpdate,IsActive,Extention,MimeType,MessageId)
        VALUES(?,?,?,?,?,unixepoch(),unixepoch(),0,?,?,0)""",
        (
            item,
            parent,
            name,
            int(key is None),
            size,
            Path(name).suffix.lstrip("."),
            mimetypes.guess_type(name)[0],
        ),
    )
    db.execute(
        "INSERT INTO td_map(item,source,display_name) VALUES(?,?,?)", (item, key, name)
    )
    return node(db, item)


def move(db, row, parent, name):
    check_name(name)
    if row["Id"] in (ROOT, TRASH) or (
        parent != TRASH and not node(db, parent)["IsFolder"]
    ):
        raise ValueError("Destino no válido")
    cursor = parent
    while cursor not in (ROOT, TRASH):
        if cursor == row["Id"]:
            raise ValueError("Una carpeta no puede contenerse a sí misma")
        cursor = node(db, cursor)["ParentId"]
    same = child(db, parent, name)
    if same and same["Id"] != row["Id"]:
        raise ValueError("Ya existe el nombre de destino")
    db.execute(
        """UPDATE FSitems SET ParentId=?,Name=?,TimeUpdate=unixepoch(),Extention=?,MimeType=? WHERE Id=?""",
        (
            parent,
            name,
            Path(name).suffix.lstrip("."),
            mimetypes.guess_type(name)[0],
            row["Id"],
        ),
    )
    db.execute("UPDATE td_map SET display_name=? WHERE item=?", (name, row["Id"]))
    return node(db, row["Id"])


def sync(db):
    with db:
        db.execute("""UPDATE FSitems AS f SET MessageId=p.message<<20,RemoteId=p.document
        FROM td_map m JOIN td_parts p ON m.source=p.key AND p.num=1
        WHERE f.Id=m.item AND p.legacy=0 AND p.message IS NOT NULL
        AND f.MessageId IS NOT (p.message<<20)""")
