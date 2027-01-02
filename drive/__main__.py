import argparse
import asyncio
import getpass
import os
import signal
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

import portalocker
from aiohttp import ClientError, ClientSession, ClientTimeout
from telethon import errors

from .browser import FRONTEND
from .catalog import DB_NAME, OLD_DB, meta, open_db, set_meta
from .database import DB_ERRORS
from .database import connect as connect_db
from .indexes import active_root
from .telegram import (
    AUTH_ERRORS,
    WAITS,
    LoginRequired,
    TelegramInputError,
    connect,
    worker,
)
from .tgvault import credentials, listen_address, running, setup


def database_path(root):
    return root / DB_NAME if (root / DB_NAME).exists() else root / OLD_DB


def status(root):
    path = database_path(root)
    with closing(connect_db(path, readonly=True)) as db:
        print("Cuenta vinculada" if meta(db, "owner") else "Cuenta sin vincular")
        saved = meta(db, "index_time")
        if meta(db, "index_sync", "1") != "1":
            print("Sincronización de la base de datos desactivada")
        elif meta(db, "index_error"):
            print("Copia pendiente: " + meta(db, "index_error"))
        elif saved:
            print(
                "Última copia de la base de datos: "
                + time.strftime("%Y-%m-%d %H:%M", time.localtime(int(saved)))
            )
        else:
            print("Primera copia de la base de datos pendiente")
        for (
            category,
            count,
            size,
        ) in db.execute("""SELECT CASE WHEN legacy THEN 'T-Drive'
            WHEN local IS NULL THEN 'Confirmados' ELSE 'En cola' END,count(*),sum(size)
            FROM td_parts GROUP BY 1"""):
            print(f"{category}: {count} bloques ({size:,} bytes)")
        for error, count in db.execute(
            "SELECT error,count(*) FROM td_parts WHERE error IS NOT NULL GROUP BY error"
        ):
            print(f"Pendientes por {error}: {count}")
        wait = int(meta(db, "wait_until", 0)) - int(time.time())
        if wait > 0:
            print(f"Espera de Telegram: {wait} s")


async def reconnect(root, gw, start):
    delay = 2
    action = "login" if start and not meta(gw.db, "owner") else "serve"
    while True:
        wait = int(meta(gw.db, "wait_until", 0)) - time.time()
        if wait > 0:
            print(f"Telegram en pausa durante {int(wait) + 1} segundos", flush=True)
            await asyncio.sleep(wait)
            continue
        try:
            async with connect(root, gw.db, action, False) as remote:
                if action == "login" and meta(gw.db, "index_message"):
                    gw.load_key()
                action = "serve"
                gw.remote = remote
                delay = 2
                try:
                    await worker(gw)
                finally:
                    gw.remote = None
        except LoginRequired as exc:
            if start and action == "serve":
                action = "login"
                continue
            print(f"{exc}. Detén el servidor antes de vincular Telegram.", flush=True)
            return
        except TelegramInputError as exc:
            print(f"Telegram sin vincular. {exc}.", flush=True)
            return
        except (ValueError, EOFError, *AUTH_ERRORS) as exc:
            print(
                f"Telegram sin vincular ({type(exc).__name__}). Detén el servidor y ejecuta login.",
                flush=True,
            )
            return
        except (OSError, errors.RPCError, *WAITS) as exc:
            print(
                f"Telegram no disponible ({type(exc).__name__}). Se reintentará la conexión.",
                flush=True,
            )
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


async def serve(root, db, start):
    loop = asyncio.get_running_loop()
    if os.name != "nt":
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    async with running(root, db, None) as (url, gw):
        print(
            f"TGVault activo en {url}. Usa status para comprobar los envíos",
            flush=True,
        )
        task = asyncio.create_task(reconnect(root, gw, start))
        cleanup = 0
        try:
            while True:
                if task.done():
                    task.result()
                if time.monotonic() >= cleanup:
                    gw.clean()
                    cleanup = time.monotonic() + 300
                try:
                    await asyncio.wait_for(gw.changed.wait(), 3)
                except TimeoutError:
                    continue
                return
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def existing_server(root):
    """Only recognize a local server that matches this installation."""
    host, port = listen_address()
    if host in ("::1", "::"):
        address = f"http://[::1]:{port}"
    elif host in ("127.0.0.1", "localhost", "0.0.0.0"):
        address = f"http://127.0.0.1:{port}"
    else:
        return None
    try:
        async with ClientSession(timeout=ClientTimeout(total=2)) as client:
            async with client.get(
                address + "/api/v4/site/config/basic", allow_redirects=False
            ) as response:
                if response.status != 200:
                    return None
                data = (await response.json())["data"]
            async with client.get(
                address + "/version.json", allow_redirects=False
            ) as response:
                frontend = await response.json() if response.status == 200 else {}
        with closing(connect_db(database_path(root), readonly=True, timeout=1)) as db:
            instance = meta(db, "instance")
            if instance and data["instance_id"] == instance:
                current = data["title"] == "TGVault" and frontend == FRONTEND
                return meta(db, "site") or address, current
    except (
        ClientError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        *DB_ERRORS,
    ):
        return None
    return None


async def main(argv=None):
    parser = argparse.ArgumentParser(description="TGVault")
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    source = init.add_mutually_exclusive_group()
    source.add_argument("--import-db", type=Path)
    source.add_argument(
        "--restore-index", type=Path, help="Copia de Mensajes guardados"
    )
    init.add_argument("--master-key", type=Path, help="Clave de una copia antigua")
    init.add_argument("--site", default=os.getenv("TD_SITE", "http://127.0.0.1:5212"))
    sub.add_parser("web-setup").add_argument(
        "--site", default=os.getenv("TD_SITE", "http://127.0.0.1:5212")
    )
    sub.add_parser("login").add_argument("--qr", action="store_true")
    sub.add_parser("logout")
    sub.add_parser("status")
    sub.add_parser("serve")
    sub.add_parser("network-reset", help="Vuelve a permitir solo este equipo")
    sub.add_parser("start", help="Vincular si hace falta y arrancar el servidor")
    sub.add_parser(
        "privacy-reset",
        help="Desactiva el cifrado privado para nuevas subidas y cancela las privadas incompletas. Los archivos anteriores necesitan su clave original.",
    ).add_argument("--confirm", action="store_true", required=True)
    sub.add_parser("purge").add_argument(
        "--confirm", action="store_true", required=True
    )
    args = parser.parse_args(argv)
    if args.action == "init" and args.master_key and not args.restore_index:
        parser.error("Usa --restore-index y --master-key juntos")
    home = Path(os.getenv("TD_HOME", "state")).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = active_root(home)
    if (
        args.action not in ("init", "start", "serve")
        and not database_path(root).is_file()
    ):
        raise ValueError("Ejecuta init antes de continuar")
    if args.action == "status":
        status(root)
        return
    lock = portalocker.Lock(home / "drive.lock", timeout=0)
    try:
        lock.acquire()
    except portalocker.exceptions.AlreadyLocked:
        if args.action != "start":
            raise
        server = await existing_server(root)
        if not server:
            raise ValueError(
                "Otra operación usa esta instalación. Espera a que termine el inicio "
                "de sesión o el arranque y vuelve a intentarlo. No borres drive.lock."
            ) from None
        url, current = server
        if current:
            print(f"TGVault ya está activo. Abre {url}")
        else:
            print(f"Hay una versión anterior activa en {url}.")
            print(
                "Espera a que terminen las transferencias, pulsa Ctrl+C en la "
                "consola anterior y vuelve a abrir TGVault.cmd."
            )
        if sys.stdin.isatty():
            input("Pulsa Intro para cerrar esta ventana. El servidor seguirá activo.")
        return
    try:
        if args.action in ("serve", "start"):
            from .wizard import run

            if not root.exists():
                if (home / "catalogs").exists() or (home / "active").exists():
                    raise ValueError("No se encuentra la instalación anterior")
                await run(home, args.action == "start")
            elif not database_path(root).is_file():
                raise ValueError("Instalación incompleta. Revisa la base de datos")
            elif (root / DB_NAME).is_file():
                with closing(connect_db(root / DB_NAME, readonly=True)) as existing:
                    pending = meta(existing, "setup_stage")
                    if not meta(existing, "initialized") or not meta(
                        existing, "password"
                    ):
                        raise ValueError(
                            "Instalación incompleta. Revisa la base de datos"
                        )
                if pending:
                    await run(home, args.action == "start")
            while True:
                root = active_root(home)
                with closing(open_db(root)) as db:
                    if (
                        not meta(db, "initialized")
                        or not meta(db, "password")
                        or meta(db, "setup_stage")
                    ):
                        raise ValueError(
                            "Instalación incompleta. Revisa la base de datos"
                        )
                    await serve(root, db, args.action == "start")
                if active_root(home) == root:
                    return
        if args.action == "init":
            if root.exists():
                raise ValueError("Ya existe una instancia. Se ha conservado")
            if not args.restore_index and not args.import_db:
                args.import_db = next(
                    (
                        path
                        for path in (home / OLD_DB, Path.cwd() / OLD_DB)
                        if path.is_file()
                    ),
                    None,
                )
            if args.import_db:
                print(f"Se ha detectado una base de T-Drive en {args.import_db}.")
                print(
                    f"Al crear la cuenta se convertirá a {DB_NAME}. El original se conservará."
                )
        elif not (root / DB_NAME).exists():
            print(f"Actualizando la base de datos a {DB_NAME}. Se conservará {OLD_DB}.")
        if args.action in ("init", "web-setup"):
            username = input("Nombre de usuario de TGVault > ").strip()
            password = getpass.getpass("Nueva contraseña web (mínimo 12 caracteres) > ")
            if password != getpass.getpass("Repite la contraseña > "):
                raise ValueError("Las contraseñas no coinciden")
            if args.action == "web-setup":
                with closing(open_db(root)) as db:
                    credentials(db, username, password, args.site)
                print(
                    "Acceso web actualizado. Se han cerrado las sesiones web anteriores"
                )
                return
            await setup(
                home,
                username,
                password,
                args.site,
                args.import_db,
                restore=args.restore_index,
                master_key=args.master_key,
            )
            print("Base de datos preparada. Ejecuta login para vincular Telegram")
            return
        with closing(open_db(root)) as db:
            if not meta(db, "initialized"):
                raise ValueError("Instancia incompleta. Revisa la copia de seguridad")
            if args.action == "network-reset":
                with db:
                    db.execute(
                        "DELETE FROM td_meta WHERE name IN ('network','tls','https_enhanced','https_maximum')"
                    )
                print("Acceso restablecido a Solo este equipo.")
                if "TD_LISTEN" in os.environ:
                    print("Quita TD_LISTEN para aplicar este ajuste al arrancar.")
                return
            if args.action == "privacy-reset":
                print(
                    "Los archivos privados anteriores siguen necesitando su clave original."
                )
                with db:
                    db.execute(
                        "DELETE FROM td_staging WHERE upload LIKE 'v1.%' OR upload LIKE 'v2.%'"
                    )
                    db.execute(
                        "DELETE FROM td_uploads WHERE id LIKE 'v1.%' OR id LIKE 'v2.%'"
                    )
                    set_meta(db, "recipient", "")
                    set_meta(db, "mode", "standard")
                    set_meta(db, "index_sync", 0)
                    db.execute(
                        "DELETE FROM td_meta WHERE name IN ('reset_pending','export_locked')"
                    )
                    db.execute("DELETE FROM td_sessions")
                    db.execute(
                        "DELETE FROM td_meta WHERE name IN ('public','preparing','index_digest','key_method')"
                    )
                print(
                    "Subidas privadas incompletas canceladas. Modo Estándar activo. La sincronización queda pausada hasta que la actives en Preferencias."
                )
                return
            async with connect(
                root, db, args.action, getattr(args, "qr", False)
            ) as remote:
                if args.action == "purge":
                    await remote.purge()
                else:
                    print("Sesión vinculada" if remote else "Sesión cerrada")
    finally:
        lock.release()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except portalocker.exceptions.LockException:
        raise SystemExit(
            "Otra instancia utiliza el directorio. Detén el servidor primero"
        )
    except AUTH_ERRORS:
        raise SystemExit("Sesión revocada o caducada. Ejecuta login")
    except WAITS:
        raise SystemExit("Espera a que termine la pausa de Telegram")
    except errors.RPCError as exc:
        raise SystemExit(f"Telegram rechazó la operación ({type(exc).__name__})")
    except (RuntimeError, ValueError, OSError, *DB_ERRORS) as exc:
        raise SystemExit(str(exc))
