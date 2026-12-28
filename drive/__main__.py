import argparse
import asyncio
import getpass
import os
import signal
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path

import portalocker
from telethon import errors

from .catalog import DB_NAME, meta, open_db, sync
from .cloudreve import credentials, running, setup
from .telegram import AUTH_ERRORS, WAITS, connect, worker


def status(root):
    path = root / DB_NAME
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        print("Cuenta vinculada" if meta(db, "owner") else "Cuenta sin vincular")
        for (
            category,
            count,
            size,
        ) in db.execute("""SELECT CASE WHEN legacy THEN 'T-Drive'
            WHEN local IS NULL THEN 'Confirmados' ELSE 'En cola' END,count(*),sum(size)
            FROM td_parts GROUP BY 1"""):
            print(f"{category} · {count} bloques · {size:,} bytes")
        for error, count in db.execute(
            "SELECT error,count(*) FROM td_parts WHERE error IS NOT NULL GROUP BY error"
        ):
            print(f"Pendientes por {error} · {count}")
        wait = int(meta(db, "wait_until", 0)) - int(time.time())
        if wait > 0:
            print(f"Espera de Telegram · {wait} s")


async def serve(root, db, remote):
    loop = asyncio.get_running_loop()
    if os.name != "nt":
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    async with running(root, db, remote) as (url, gw):
        print(
            f"TelegramDrive activo en {url}. Usa status para comprobar los envíos",
            flush=True,
        )
        task = asyncio.create_task(worker(gw))
        cleanup = 0
        try:
            while True:
                if task.done():
                    task.result()
                if time.monotonic() >= cleanup:
                    gw.clean()
                    cleanup = time.monotonic() + 300
                try:
                    sync(db)
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc):
                        raise
                await asyncio.sleep(3)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def main():
    parser = argparse.ArgumentParser(
        description="Cloudreve con almacenamiento en Telegram"
    )
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--import-db", type=Path)
    init.add_argument("--site", default=os.getenv("TD_SITE", "http://127.0.0.1:5212"))
    sub.add_parser("web-setup").add_argument(
        "--site", default=os.getenv("TD_SITE", "http://127.0.0.1:5212")
    )
    sub.add_parser("login").add_argument("--qr", action="store_true")
    sub.add_parser("logout")
    sub.add_parser("status")
    sub.add_parser("serve")
    sub.add_parser("purge").add_argument(
        "--confirm", action="store_true", required=True
    )
    args = parser.parse_args()
    home = Path(os.getenv("TD_HOME", "state")).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = home / "instance"
    if args.action != "init" and not (root / DB_NAME).is_file():
        raise ValueError("Ejecuta init antes de continuar")
    if args.action == "status":
        status(root)
        return
    with portalocker.Lock(home / "drive.lock", timeout=0):
        if args.action in ("init", "web-setup"):
            email = input("Correo del administrador de TelegramDrive > ").strip()
            password = getpass.getpass("Nueva contraseña web (mínimo 12 caracteres) > ")
            if password != getpass.getpass("Repite la contraseña > "):
                raise ValueError("Las contraseñas no coinciden")
            if args.action == "web-setup":
                with closing(open_db(root)) as db:
                    credentials(db, email, password, args.site)
                print(
                    "Acceso web actualizado. Se han cerrado las sesiones web anteriores"
                )
                return
            await setup(home, email, password, args.site, args.import_db)
            print("Índice preparado. Ejecuta login para vincular Telegram")
            return
        with closing(open_db(root)) as db:
            if not meta(db, "initialized"):
                raise ValueError("Instancia incompleta. Revisa la copia de seguridad")
            async with connect(
                root, db, args.action, getattr(args, "qr", False)
            ) as remote:
                if args.action == "serve":
                    await serve(root, db, remote)
                elif args.action == "purge":
                    await remote.purge()
                else:
                    print("Sesión vinculada" if remote else "Sesión cerrada")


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
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        raise SystemExit(str(exc))
