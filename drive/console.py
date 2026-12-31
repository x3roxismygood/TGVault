"""Lectura cancelable de la consola durante la vinculación de Telegram."""

import asyncio
import os
import sys
import threading
from contextlib import contextmanager


@contextmanager
def echo_mode(fd, secret):
    if not secret or os.name == "nt" or not os.isatty(fd):
        yield
        return
    import termios

    original = termios.tcgetattr(fd)
    hidden = original.copy()
    hidden[3] &= ~termios.ECHO
    try:
        termios.tcsetattr(fd, termios.TCSANOW, hidden)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, original)


async def windows_line(secret):
    import msvcrt

    chars = []
    special = False
    while True:
        if not msvcrt.kbhit():
            await asyncio.sleep(0.035)
            continue
        key = msvcrt.getwch()
        if special:
            special = False
        elif key in ("\x00", "\xe0"):
            special = True
        elif key in ("\r", "\n"):
            return "".join(chars)
        elif key == "\x03":
            raise KeyboardInterrupt
        elif key == "\x1a":
            raise EOFError
        elif key == "\b":
            if chars:
                chars.pop()
                if not secret:
                    print("\b \b", end="", flush=True)
        elif key.isprintable():
            chars.append(key)
            if not secret:
                print(key, end="", flush=True)


async def redirected_line(fd):
    # Una tubería no admite add_reader en el bucle Proactor de Windows.
    # No mantener bloqueado el búfer de sys.stdin ni el ejecutor de asyncio.
    done = threading.Event()
    data = bytearray()

    def read():
        try:
            while byte := os.read(fd, 1):
                data.extend(byte)
                if byte == b"\n":
                    break
        except OSError:
            data.clear()
        finally:
            done.set()

    threading.Thread(target=read, daemon=True).start()
    while not done.is_set():
        await asyncio.sleep(0.035)
    return bytes(data)


async def prompt(label, *, secret=False):
    fd = sys.stdin.fileno()
    terminal = os.isatty(fd)
    with echo_mode(fd, secret):
        print(label, end="", flush=True)
        try:
            if not terminal:
                line = await redirected_line(fd)
            elif os.name == "nt":
                return await windows_line(secret)
            else:
                loop = asyncio.get_running_loop()
                ready = asyncio.Event()
                loop.add_reader(fd, ready.set)
                try:
                    await ready.wait()
                    line = os.read(fd, 4096)
                finally:
                    loop.remove_reader(fd)
            if not line:
                raise EOFError
            return line.decode(sys.stdin.encoding or "utf-8").rstrip("\r\n")
        finally:
            if secret or os.name == "nt":
                print(flush=True)
