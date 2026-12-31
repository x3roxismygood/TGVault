import os
import sqlite3
from contextlib import closing

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .catalog import DB_NAME, SCHEMA
from .gateway import sha

HEADER = b"TGVault index v1\n"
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


def restore_index(root, archive, master_key):
    key = master_key.read_bytes()
    payload = archive.read_bytes()
    start = len(HEADER)
    if not payload.startswith(HEADER) or len(payload) < start + 28 or len(key) != 32:
        raise ValueError("Copia o clave de TGVault no válida")
    try:
        plain = AESGCM(key).decrypt(
            payload[start : start + 12], payload[start + 12 :], HEADER
        )
    except InvalidTag:
        raise ValueError(
            "La clave no corresponde a esta copia o el archivo está dañado"
        ) from None
    (root / DB_NAME).write_bytes(plain)
    (root / "master.key").write_bytes(key)
    return sha(payload)
