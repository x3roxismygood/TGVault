import asyncio
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from .catalog import (
    DB_NAME,
    SCHEMA,
    configure,
    meta,
    migrate_formats,
    open_db,
    set_meta,
    upgrade_mode,
)
from .console import prompt
from .gateway import master_path, sha
from .privacy import seal

SEALED = b"TGVault index v2\n"
PREFIXES = {
    "password": b"TGVault password v1\n",
    "passkey": b"TGVault passkey v1\n",
    "ssh": SEALED,
}


def index_marker(caption):
    # Las copias anteriores usaban un punto medio en el mismo mensaje.
    match = re.fullmatch(r"TGVault [-\xb7] ([0-9a-f]{32})", caption or "")
    return match[1] if match else None


def sealed_header(archive):
    for prefix in PREFIXES.values():
        if archive.startswith(prefix):
            return archive[: len(prefix) + 48]
    return b""


SETTINGS = (
    "key_method",
    "initialized",
    "owner",
    "pins",
    "recipient",
    "index_id",
    "generation",
    "mode",
    "export_locked",
    "public",
    "revision",
)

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
    "td_formats",
    "td_keys",
)


SQLITE = b"SQLite format 3\0"


def snapshot(root, previous):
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
                if table == "td_retired":
                    continue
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
            db.execute(
                f"""INSERT INTO td_meta SELECT name,value FROM src.td_meta
                WHERE name IN ({",".join("?" for _ in SETTINGS)}) ORDER BY name""",
                SETTINGS,
            )
        mode = meta(db, "mode")
        method = meta(db, "key_method")
        legacy = db.execute(
            "SELECT 1 FROM td_formats WHERE mode='inherited' LIMIT 1"
        ).fetchone()
        if mode == "standard":
            if legacy or meta(db, "recipient"):
                raise ValueError(
                    "Hay archivos de una versión anterior. Elige Aumentada o Máxima para respaldarlos."
                )
            db.execute("DELETE FROM td_keys")
            db.execute(
                "DELETE FROM td_meta WHERE name IN ('public','generation','export_locked')"
            )
        plain = db.serialize()
        digest = sha(plain)
        if digest == previous:
            return
        if mode == "standard":
            return digest, plain
        if mode == "enhanced" and not method:
            # Compatibilidad con cuentas que aún usan el archivo de recuperación anterior.
            cipher = AESGCM(master_path(root, db).read_bytes())
            nonce = os.urandom(12)
            return digest, HEADER + nonce + cipher.encrypt(nonce, plain, HEADER)
        public = bytes.fromhex(meta(db, "public", ""))
        if len(public) != 1216 or sha(public) != meta(db, "recipient"):
            raise ValueError("Abre tu clave en Preferencias para proteger la copia")
        header = PREFIXES.get(method, SEALED) + bytes.fromhex(
            meta(db, "index_id") + meta(db, "recipient")
        )
        if legacy:
            plain = master_path(root, db).read_bytes() + plain
        return digest, header + seal(public, plain, header)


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
        raise ValueError("Archivo de recuperación no válido")
    salt = payload[start : start + 16]
    nonce = payload[start + 16 : start + 28]
    try:
        return key_cipher(passphrase, salt).decrypt(
            nonce, payload[start + 28 :], KEY_HEADER
        )
    except InvalidTag:
        raise ValueError(
            "Contraseña incorrecta o archivo de recuperación dañado"
        ) from None


async def read_master_key(path):
    if not path.is_file():
        raise OSError("Selecciona la clave de recuperación")
    with path.open("rb") as file:
        payload = file.read(KEY_SIZE + 1)
    if len(payload) == 32 and not payload.startswith(KEY_HEADER):
        return payload
    if len(payload) != KEY_SIZE or not payload.startswith(KEY_HEADER):
        raise OSError("Archivo de recuperación no válido")
    while True:
        phrase = await prompt(
            "Contraseña de recuperación (Intro para cancelar) > ",
            secret=True,
        )
        if not phrase:
            raise ValueError("Restauración cancelada")
        try:
            return await asyncio.to_thread(decrypt_key, payload, phrase)
        except ValueError as exc:
            print(exc)


async def restore_index(root, archive, master_key=None):
    payload = archive.read_bytes()
    if payload.startswith(SQLITE):
        if master_key:
            raise ValueError("Esta copia no requiere clave")
        key, plain = None, payload
    else:
        key = await read_master_key(master_key)
        plain = decrypt_index(payload, key)
    if (root / DB_NAME).exists():
        raise ValueError("Ya existe la base de datos de destino")
    with closing(open_db(root)) as db:
        configure(db, "")
        install_index(root, db, plain, key, None, sha(payload), sealed=b"")
        with db:
            db.execute("DELETE FROM td_meta WHERE name='index_digest'")
    return sha(payload)


def empty_index(db, *, bound=False):
    if (not bound and meta(db, "owner")) or any(
        meta(db, name) for name in ("index_id", "pins", "recipient")
    ):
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


def install_index(root, db, plain, key, msg, digest, *, sealed=None):
    # Durante el inicio de sesión la web ya puede aceptar subidas.
    if not empty_index(db, bound=True) or (
        msg and meta(db, "owner", str(msg.chat_id)) != str(msg.chat_id)
    ):
        raise ValueError(
            "La base de datos local ha cambiado. Se cancela la restauración"
        )
    db.execute("ATTACH ':memory:' AS saved")
    try:
        db.deserialize(plain, name="saved")
        if key is None:
            # En Estándar la copia no está autenticada. Solo admitimos las tablas del catálogo.
            with closing(sqlite3.connect(":memory:")) as schema:
                schema.executescript(SCHEMA)
                sql = "SELECT name,sql FROM {}.sqlite_schema WHERE type='table'"
                if dict(db.execute(sql.format("saved"))) != dict(
                    schema.execute(sql.format("main"))
                ):
                    raise ValueError("Esquema de copia incorrecto")
            if db.execute(
                "SELECT 1 FROM saved.td_retired UNION ALL SELECT 1 FROM saved.td_keys LIMIT 1"
            ).fetchone():
                raise ValueError("La copia contiene operaciones o claves locales")
        if db.execute("PRAGMA saved.quick_check").fetchone()[0] != "ok":
            raise ValueError("La base de datos de la copia no es válida")
        if db.execute(
            "SELECT 1 FROM saved.sqlite_schema WHERE type IN ('trigger','view')"
        ).fetchone():
            raise ValueError("Esquema de copia incorrecto")
        settings = dict(db.execute("SELECT name,value FROM saved.td_meta"))
        if settings.get("mode", "inherited") not in (
            "inherited",
            "standard",
            "maximum",
            "enhanced",
        ):
            raise ValueError("Modo desconocido")
        if (
            not re.fullmatch("[a-f0-9]{32}", settings.get("index_id", ""))
            or not settings.get("owner", "").isdecimal()
        ):
            raise ValueError("Identificador de base de datos incorrecto")
        if (
            key is None
            and not sealed
            and (
                settings.get("mode") != "standard"
                or settings.get("recipient")
                or settings.get("public")
                or settings.get("generation")
            )
        ):
            raise ValueError("La copia no es del modo Estándar")
        method = settings.get("key_method", "")
        if method and (
            method not in PREFIXES
            or settings.get("mode")
            != ("enhanced" if method == "password" else "maximum")
        ):
            raise ValueError("Método de cifrado no válido")
        if settings.get("mode") in ("enhanced", "maximum"):
            public = bytes.fromhex(settings.get("public", ""))
            if len(public) != (
                32 if settings["mode"] == "enhanced" and not method else 1216
            ) or sha(public) != settings.get("recipient"):
                raise ValueError("Falta la clave de verificación")
            if settings["mode"] == "enhanced" and not settings.get("export_locked"):
                raise ValueError("Copia de recuperación sin confirmar")
        if settings.get("mode") == "maximum" or method == "password":
            expected = PREFIXES.get(method, SEALED) + bytes.fromhex(
                settings["index_id"] + settings["recipient"]
            )
            if sealed != expected:
                raise ValueError("La copia no corresponde a esta clave")
        elif sealed:
            raise ValueError("Método de recuperación incorrecto")
        if msg and (
            settings.get("owner") != str(msg.chat_id)
            or (msg.raw_text and index_marker(msg.raw_text) != settings["index_id"])
        ):
            raise ValueError("La base de datos no corresponde a esta cuenta o mensaje")
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            pending = Path(tmp) / "master.key"
            if key is not None:
                pending.write_bytes(key)
            with db:
                db.execute("DELETE FROM main.td_map")
                db.execute("DELETE FROM main.FSitems")
                for table in TABLES:
                    if table in ("td_keys", "td_formats") and not settings.get("mode"):
                        continue
                    db.execute(f"INSERT INTO main.{table} SELECT * FROM saved.{table}")
                if not settings.get("mode"):
                    migrate_formats(db)
                for name in SETTINGS:
                    if name in settings:
                        set_meta(db, name, settings[name])
                if msg and msg.id:
                    date = msg.edit_date or msg.date
                    set_meta(db, "index_message", msg.id)
                    set_meta(db, "index_time", int(date.timestamp()))
                set_meta(db, "index_restore", digest)
                set_meta(db, "index_digest", sha(plain))
                set_meta(db, "index_mode", meta(db, "mode", "inherited"))
                if (
                    db.execute("PRAGMA main.foreign_key_check").fetchone()
                    or db.execute("""SELECT 1 FROM td_objects o LEFT JOIN td_formats f USING(key)
                   LEFT JOIN td_private p USING(key) WHERE f.mode IS NULL OR f.mode NOT IN ('standard','enhanced','maximum','inherited','import')
                   OR (f.mode IN ('enhanced','maximum') AND p.context IS NULL)
                   OR (f.mode IN ('standard','import') AND p.context IS NOT NULL)""").fetchone()
                ):
                    raise ValueError("Base de datos incompleta")
                if db.execute(
                    """SELECT 1 FROM td_formats f LEFT JOIN td_keys k USING(generation)
                    WHERE f.mode='inherited' AND (f.generation IS NULL OR (f.generation<>? AND k.wrapped IS NULL))
                    UNION ALL SELECT 1 FROM td_parts p LEFT JOIN td_formats f USING(key)
                    WHERE p.local IS NOT NULL OR f.mode IS NULL OR (f.mode='import')<>p.legacy""",
                    (meta(db, "generation", ""),),
                ).fetchone():
                    raise ValueError("Faltan bloques o claves de servidor")
                for generation, wrapped in db.execute(
                    "SELECT generation,wrapped FROM td_keys"
                ):
                    AESGCM(key).decrypt(
                        wrapped[:12],
                        wrapped[12:],
                        b"TGVault/key/" + generation.encode(),
                    )
                db.execute("DELETE FROM td_meta WHERE name='restore_pending'")
                if (
                    key is None
                    and db.execute(
                        "SELECT 1 FROM td_formats WHERE mode='inherited' LIMIT 1"
                    ).fetchone()
                ):
                    raise ValueError("Falta la clave de la copia anterior")
                if key is not None and (
                    db.execute(
                        "SELECT 1 FROM td_formats WHERE mode='inherited' LIMIT 1"
                    ).fetchone()
                    or (settings.get("mode") == "enhanced" and not method)
                ):
                    pending.replace(master_path(root, db))
                upgrade_mode(db)
    finally:
        db.execute("DETACH saved")
