import os
import secrets
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import sqlcipher3
from cryptography.fernet import Fernet, InvalidToken

if os.name == "nt":
    import pywintypes
    import win32crypt

    KEY_ERRORS = (OSError, pywintypes.error)
else:
    KEY_ERRORS = (OSError, InvalidToken, ValueError)

SQLITE = b"SQLite format 3\0"
DB_ERRORS = (sqlite3.Error, sqlcipher3.Error)
INTEGRITY_ERRORS = (sqlite3.IntegrityError, sqlcipher3.IntegrityError)


def host_key(create):
    directory = Path(os.getenv("TD_KEY_DIR", Path.home() / ".local/share/tgvault"))
    path = directory / "host.key"
    if create and not path.exists():
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as file:
                file.write(Fernet.generate_key())
                file.flush()
                os.fsync(file.fileno())
    return Fernet(path.read_bytes())


def local_key(root, *, create=False):
    path = root / "local.key"
    if create and not path.exists():
        key = secrets.token_bytes(32)
        try:
            if os.name == "nt":
                wrapped = win32crypt.CryptProtectData(
                    key, "TGVault", None, None, None, 1
                )
            else:
                wrapped = host_key(True).encrypt(key)
        except KEY_ERRORS as exc:
            raise ValueError("No se pudo proteger la clave local de TGVault") from exc
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as file:
            file.write(wrapped)
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name, path)
    try:
        wrapped = path.read_bytes()
        if os.name == "nt":
            key = win32crypt.CryptUnprotectData(wrapped, None, None, None, 1)[1]
        else:
            key = host_key(False).decrypt(wrapped)
    except KEY_ERRORS as exc:
        raise ValueError("No se pudo abrir la clave local de TGVault") from exc
    if len(key) != 32:
        raise ValueError("La clave local de TGVault no es válida")
    return "x'" + key.hex() + "'"


def connect(path, *, readonly=False, timeout=10):
    encrypted = False
    if path.exists():
        with path.open("rb") as file:
            header = file.read(len(SQLITE))
            encrypted = bool(header) and header != SQLITE
    driver = sqlcipher3 if encrypted else sqlite3
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "")
    key = local_key(path.parent) if encrypted else None
    db = driver.connect(uri, uri=True, timeout=timeout)
    try:
        if key:
            db.set_key(key.encode())
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        db.row_factory = driver.Row
        return db
    except sqlcipher3.DatabaseError as exc:
        db.close()
        raise ValueError("Comprueba la clave local y la base de datos") from exc
    except sqlite3.Error:
        db.close()
        raise


class Database:
    # La web y la cola conservan la misma referencia al activar el cifrado.
    def __init__(self, path):
        self.path = path
        self.db = connect(path)
        self.changes = 0
        self.tracking = False

    def track_index(self):
        # Los disparadores son locales a la conexión y no forman parte de las copias.
        for table in ("entries", "td_metadata", "td_trash", "td_meta"):
            for operation in ("INSERT", "UPDATE", "DELETE"):
                guard = ""
                if table == "td_meta":
                    row = "OLD" if operation == "DELETE" else "NEW"
                    guard = f"WHEN {row}.name='pins'"
                self.db.execute(f"""CREATE TEMP TRIGGER dirty_{table}_{operation}
                    AFTER {operation} ON main.{table} {guard} BEGIN
                    INSERT INTO td_meta VALUES('index_dirty',1)
                    ON CONFLICT(name) DO UPDATE SET value=value+1; END""")
        self.tracking = True

    def __getattr__(self, name):
        return getattr(self.db, name)

    def __enter__(self):
        self.db.__enter__()
        return self

    def __exit__(self, *args):
        return self.db.__exit__(*args)

    @property
    def total_changes(self):
        return self.changes + self.db.total_changes

    def encrypt(self):
        if isinstance(self.db, sqlcipher3.Connection):
            return
        if self.db.in_transaction:
            raise RuntimeError("Hay una transacción pendiente")
        if self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise ValueError("Cierra las otras conexiones a la base de datos")
        root = self.path.parent
        key = local_key(root, create=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            target = Path(tmp) / self.path.name
            with closing(sqlcipher3.connect(str(self.path))) as source:
                source.execute("PRAGMA temp_store=MEMORY")
                source.execute("PRAGMA trusted_schema=OFF")
                source.execute(
                    "ATTACH DATABASE ? AS encrypted KEY ?", (str(target), key)
                )
                source.execute("SELECT sqlcipher_export('encrypted')").fetchall()
                version = source.execute("PRAGMA user_version").fetchone()[0]
                source.execute(f"PRAGMA encrypted.user_version={version}")
                source.execute("DETACH DATABASE encrypted")
            with closing(sqlcipher3.connect(str(target))) as check:
                check.set_key(key.encode())
                damaged = check.execute("PRAGMA cipher_integrity_check").fetchone()
                if damaged or check.execute("PRAGMA integrity_check").fetchall() != [
                    ("ok",)
                ]:
                    raise ValueError("No se pudo verificar la base de datos cifrada")
            self.changes = self.total_changes
            self.db.close()
            try:
                target.replace(self.path)
            finally:
                self.db = connect(self.path)
                if self.tracking:
                    self.track_index()
