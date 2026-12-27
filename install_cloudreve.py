"""Fetch and verify an official, unmodified binary from the upstream release."""

import hashlib
import platform
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

HASHES = {
    "linux_amd64": "162494ef4a0f388d2e88684a97cc2910d4aaeee540aee12c41daa10b68f6dd64",
    "linux_arm64": "fac3c61fe7dfbabb7db4f2e5029acd0f74113511b48faa0c0d8f6f0538ff9b86",
    "windows_amd64": "18626c57d72e3f073db84d1a4db3f2dc3087a170ca5639cb163dd989be9b0fe8",
    "windows_arm64": "0463f488aa5d5b22a3b805ab7ff4f43c7b04b98c9baa893254c7a4aab7899828",
}


def install(directory, archive=None):
    arch = (
        platform.machine()
        .lower()
        .replace("x86_64", "amd64")
        .replace("aarch64", "arm64")
    )
    target = platform.system().lower() + "_" + arch
    if target not in HASHES:
        raise SystemExit("Plataforma no soportada")
    win = target.startswith("windows")
    suffix = "zip" if win else "tar.gz"
    name = "cloudreve.exe" if win else "cloudreve"
    with TemporaryDirectory() as temp:
        if not archive:
            url = "https://github.com/cloudreve/cloudreve/releases/download/4.20.0/"
            archive = Path(temp) / "release"
            urllib.request.urlretrieve(
                url + f"cloudreve_4.20.0_{target}.{suffix}", archive
            )
        if hashlib.sha256(archive.read_bytes()).hexdigest() != HASHES[target]:
            raise SystemExit("La suma SHA-256 de Cloudreve no coincide")
        directory.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) if win else tarfile.open(archive) as files:
            for entry in (name, "LICENSE"):
                content = files.read(entry) if win else files.extractfile(entry).read()
                (
                    directory / (entry if entry == name else "Cloudreve.LICENSE")
                ).write_bytes(content)
        (directory / name).chmod(0o755)


if __name__ == "__main__":
    install(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
