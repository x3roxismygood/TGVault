import asyncio
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from .catalog import DB_NAME, SCHEMA, meta, set_meta
from .console import prompt
from .gateway import sha

HEADER = b"TGVault index v1\n"
KEY_HEADER = b"TGVault master.key v1\n"
# Cabecera, sal, nonce, clave y etiqueta de autenticación.
KEY_SIZE = len(KEY_HEADER) + 16 + 12 + 32 + 16
TABLES = (
    "FSitems",
    "td_map",
    "td_trash",
    "td_metadata",
    "td_objects",
    "td_private",
    "td_parts",
    "td_retired",
)


def snapshot(root, cipher, previous):
    # Una base nueva evita copiar sesiones y restos de filas borradas.
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript(SCHEMA)
        db.execute(
            "ATTACH ? AS src", ((root / DB_NAME).resolve().as_uri() + "?mode=ro",)
        )
        with db:
            db.execute("BEGIN")
            if db.execute(
                "SELECT 1 FROM src.td_parts WHERE local IS NOT NULL LIMIT 1"
            ).fetchone():
                return
            for table in TABLES:
                # El orden de las columnas puede variar en índices de T-Drive.
                source = {
                    r[1].lower() for r in db.execute(f"PRAGMA src.table_info({table})")
                }
                columns = ",".join(
                    r[1]
                    for r in db.execute(f"PRAGMA main.table_info({table})")
                    if r[1].lower() in source
                )
                db.execute(
                    f"INSERT INTO main.{table}({columns}) SELECT {columns} FROM src.{table}"
                )
            db.execute("""INSERT INTO td_meta SELECT name,value FROM src.td_meta
                WHERE name IN ('initialized','owner','pins','recipient','index_id') ORDER BY name""")
        plain = db.serialize()
    digest = sha(plain)
    if digest == previous:
        return
    nonce = os.urandom(12)
    return digest, HEADER + nonce + cipher.encrypt(nonce, plain, HEADER)


def decrypt_index(payload, key):
    start = len(HEADER)
    if not payload.startswith(HEADER) or len(payload) < start + 28 or len(key) != 32:
        raise ValueError("Copia o clave de TGVault no válida")
    try:
        return AESGCM(key).decrypt(
            payload[start : start + 12], payload[start + 12 :], HEADER
        )
    except InvalidTag:
        raise ValueError(
            "La clave no corresponde a esta copia o el archivo está dañado"
        ) from None


def key_cipher(passphrase, salt):
    kdf = Argon2id(salt=salt, length=32, iterations=3, lanes=4, memory_cost=65536)
    return AESGCM(kdf.derive(passphrase.encode()))


def encrypt_key(key, passphrase):
    salt, nonce = os.urandom(16), os.urandom(12)
    sealed = key_cipher(passphrase, salt).encrypt(nonce, key, KEY_HEADER)
    return KEY_HEADER + salt + nonce + sealed


def decrypt_key(payload, passphrase):
    start = len(KEY_HEADER)
    if len(payload) != KEY_SIZE or not payload.startswith(KEY_HEADER):
        raise ValueError("Archivo master.key no válido")
    salt = payload[start : start + 16]
    nonce = payload[start + 16 : start + 28]
    try:
        return key_cipher(passphrase, salt).decrypt(
            nonce, payload[start + 28 :], KEY_HEADER
        )
    except InvalidTag:
        raise ValueError("Contraseña incorrecta o archivo master.key dañado") from None


async def read_master_key(path):
    if not path.is_file():
        raise OSError("Selecciona el archivo master.key")
    with path.open("rb") as file:
        payload = file.read(KEY_SIZE + 1)
    if len(payload) == 32 and not payload.startswith(KEY_HEADER):
        return payload
    if len(payload) != KEY_SIZE or not payload.startswith(KEY_HEADER):
        raise OSError("Archivo master.key no válido")
    while True:
        phrase = await prompt(
            "Contraseña de recuperación de master.key (Intro para cancelar) > ",
            secret=True,
        )
        if not phrase:
            raise ValueError("Restauración cancelada")
        try:
            return await asyncio.to_thread(decrypt_key, payload, phrase)
        except ValueError as exc:
            print(exc)


async def restore_index(root, archive, master_key):
    key = await read_master_key(master_key)
    payload = archive.read_bytes()
    plain = decrypt_index(payload, key)
    (root / DB_NAME).write_bytes(plain)
    (root / "master.key").write_bytes(key)
    return sha(payload)


def empty_index(db):
    if any(meta(db, name) for name in ("owner", "index_id", "pins", "recipient")):
        return False
    if (
        db.execute("""SELECT count(*) FROM FSitems WHERE Id IN ('-1','0')
        OR (Id='1' AND Name='Documentos nuevos' AND ParentId='0')""").fetchone()[0]
        != 3
    ):
        return False
    return not db.execute("""SELECT 1 FROM FSitems WHERE Id NOT IN ('-1','0','1')
        UNION ALL SELECT 1 FROM td_metadata
        UNION ALL SELECT 1 FROM td_trash
        UNION ALL SELECT 1 FROM td_objects
        UNION ALL SELECT 1 FROM td_uploads
        UNION ALL SELECT 1 FROM td_retired LIMIT 1""").fetchone()


def install_index(root, db, plain, key, msg, digest):
    # Durante el inicio de sesión la web ya puede aceptar subidas.
    if not empty_index(db):
        raise ValueError("El índice local ha cambiado. Se cancela la restauración")
    db.execute("ATTACH ':memory:' AS saved")
    try:
        db.deserialize(plain, name="saved")
        if db.execute("PRAGMA saved.quick_check").fetchone()[0] != "ok":
            raise ValueError("El índice de la copia no es válido")
        settings = dict(db.execute("SELECT name,value FROM saved.td_meta"))
        if settings.get("owner") != str(
            msg.chat_id
        ) or msg.raw_text != "TGVault · " + settings.get("index_id", ""):
            raise ValueError("El índice no corresponde a esta cuenta o mensaje")
        date = msg.edit_date or msg.date
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            pending = Path(tmp) / "master.key"
            pending.write_bytes(key)
            with db:
                db.execute("DELETE FROM main.td_map")
                db.execute("DELETE FROM main.FSitems")
                for table in TABLES:
                    db.execute(f"INSERT INTO main.{table} SELECT * FROM saved.{table}")
                for name in ("owner", "index_id", "pins", "recipient"):
                    if name in settings:
                        set_meta(db, name, settings[name])
                set_meta(db, "index_message", msg.id)
                set_meta(db, "index_time", int(date.timestamp()))
                set_meta(db, "index_restore", digest)
                set_meta(db, "index_digest", sha(plain))
                pending.replace(root / "master.key")
    finally:
        db.execute("DETACH saved")
