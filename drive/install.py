"""Preparación del entorno virtual del lanzador de Windows."""

import hashlib
import struct
import subprocess
import sys
from pathlib import Path


def check_python(version, bits):
    if version < (3, 11) or bits != 64:
        raise SystemExit(
            "TGVault requiere Python 3.11 o posterior de 64 bits. Revisa también .venv."
        )


def install():
    requirements = Path("requirements.txt")
    marker = Path(sys.prefix) / "td-installed"
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest().encode("ascii")
    if marker.is_file() and marker.read_bytes() == digest:
        return
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(requirements)], check=False
    )
    if result.returncode:
        raise SystemExit(result.returncode)
    marker.write_bytes(digest)


if __name__ == "__main__":
    check_python(sys.version_info, struct.calcsize("P") * 8)
    if sys.argv[1:] == ["--install"]:
        install()
