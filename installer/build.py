"""Construye el MSI de Windows x64 sin instalar el servicio en el equipo."""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = ROOT / ".work" / "WIN-x64"
WHEELS = OUT / "wheels"
WIX = OUT / "tool" / "wix.exe"
VERSION = "5.0.2"
PYTHON = "3.13.16"
PYTHON_SHA = "97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297"
PY = f"python-{PYTHON}-embed-amd64.zip"
BRAND = (
    "favicon.ico",
    "favicon.svg",
    "icono-app.svg",
    "icono-app-192.png",
    "icono-app-512.png",
    "horizontal-transparente-para-fondo-claro.svg",
    "horizontal-transparente-para-fondo-oscuro.svg",
)


def sha(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def run(*args, cwd=OUT):
    subprocess.run(args, cwd=cwd, check=True)


def pip(command, *args):
    run(sys.executable, "-m", "pip", "--disable-pip-version-check", command, *args)


def prepare(offline):
    if not offline:
        if not WIX.exists():
            run(
                "dotnet",
                "tool",
                "install",
                "wix",
                "--version",
                VERSION,
                "--tool-path",
                WIX.parent,
            )
        run(WIX, "extension", "add", "WixToolset.UI.wixext/" + VERSION)
        if not (OUT / PY).is_file():
            with urllib.request.urlopen(
                f"https://www.python.org/ftp/python/{PYTHON}/{PY}", timeout=60
            ) as res:
                (OUT / PY).write_bytes(res.read())
        pip(
            "wheel",
            "--no-deps",
            "--use-pep517",
            "--no-binary=pyvips,pyaes",
            "--wheel-dir",
            WHEELS,
            "-r",
            HERE / "sources.txt",
        )
    if sha(OUT / PY) != PYTHON_SHA:
        raise SystemExit(
            "El SHA-256 de Python no coincide con el publicado en python.org"
        )
    pip(
        "download",
        "--no-deps",
        "--only-binary=:all:",
        "--platform",
        "win_amd64",
        "--python-version",
        "3.13",
        "--dest",
        WHEELS,
        "--find-links",
        WHEELS,
        *(["--no-index"] if offline else []),
        "-r",
        HERE / "wheels.txt",
    )


def package_files():
    yield from ("LICENSE", "requirements.txt", "webcrypto/NOTICE")
    yield from ("Design/" + name for name in BRAND)
    for name in ("web.zip", "source.tar.gz", "LICENSE", "README.md"):
        yield "vendor/cloudreve-ui/" + name
    for path in sorted((ROOT / "drive").rglob("*")):
        if path.suffix in {".py", ".html", ".js", ".css", ".svg", ".mjs"} or (
            path.suffix == ".json" and any(d.endswith("locales") for d in path.parts)
        ):
            yield path.relative_to(ROOT).as_posix()


def runtime(work):
    path = work / "app" / "runtime"
    with zipfile.ZipFile(OUT / PY) as archive:
        archive.extractall(path)
    lib = path / "Lib/site-packages"
    pip(
        "install",
        "--target",
        work / "site",
        "--no-index",
        "--no-compile",
        "--only-binary=:all:",
        "--python-version",
        "3.13",
        "--platform",
        "win_amd64",
        "--find-links",
        WHEELS,
        "-r",
        ROOT / "requirements.txt",
    )
    shutil.copytree(
        work / "site",
        lib,
        ignore=shutil.ignore_patterns(
            "bin",
            "Scripts",
            "demos",
            "Demos",
            "test",
            "tests",
            "__pycache__",
            "direct_url.json",
            "pythonwin",
            "win32com",
            "win32comext",
            "adodbapi",
            "isapi",
            "*.chm",
            "*.exe",
        ),
    )
    shutil.copyfile(
        lib / "pywin32_system32/pywintypes313.dll", path / "pywintypes313.dll"
    )
    (path / "python313._pth").write_text(
        "python313.zip\n.\n..\nLib/site-packages\nLib/site-packages/win32\nLib/site-packages/win32/lib\n",
        encoding="ascii",
    )
    return path / "python.exe"


def fragment(app, source):
    wix = ET.Element("Wix", xmlns="http://wixtoolset.org/schemas/v4/wxs")
    fragment = ET.SubElement(wix, "Fragment")
    files = ET.SubElement(fragment, "ComponentGroup", Id="Files")
    directories = {Path(): "APP", Path("runtime"): "RUNTIME"}
    manifest = []
    for path in sorted(app.rglob("*")):
        rel = path.relative_to(app)
        key = hashlib.sha256(rel.as_posix().encode()).hexdigest()[:20]
        if path.is_dir():
            if rel not in directories:
                parent = ET.SubElement(
                    fragment, "DirectoryRef", Id=directories[rel.parent]
                )
                directories[rel] = "D" + key
                ET.SubElement(parent, "Directory", Id="D" + key, Name=rel.name)
            continue
        manifest.append(f"{sha(path)}  {rel.as_posix()}\n")
        if rel == Path("runtime/pythonw.exe"):
            continue
        component = ET.SubElement(
            files,
            "Component",
            Id="C" + key,
            Guid="*",
            Directory=directories[rel.parent],
        )
        ET.SubElement(component, "File", Id="F" + key, KeyPath="yes", Source=str(path))
    ET.ElementTree(wix).write(source, encoding="utf-8")
    return "".join(manifest)


def build(work):
    app = work / "app"
    python = runtime(work)
    for rel in package_files():
        target = app / rel
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / rel, target)
    run(
        python,
        "-I",
        "-B",
        "-c",
        "import win32api,win32serviceutil,servicemanager,cryptg,drive.service,drive.__main__,pyvips;"
        "assert pyvips.version(0) >= 8",
        cwd=app,
    )
    run(python, "-I", "-B", "-m", "drive", "--help", cwd=app)
    ver = re.search(
        r'__version__ = "([^"]+)"', (app / "drive/__init__.py").read_text()
    ).group(1)
    license_path = work / "license.rtf"
    license_text = (app / "LICENSE").read_text(encoding="utf-8")
    escaped = re.sub(r"([\\{}])", r"\\\1", license_text).replace("\n", "\\par\n")
    license_path.write_text(r"{\rtf1\ansi " + escaped + "}", encoding="cp1252")
    xml = work / "Files.wxs"
    manifest = fragment(app, xml)
    product = uuid.uuid5(
        uuid.NAMESPACE_URL, "TGVault/" + manifest + sha(HERE / "TGVault.wxs")
    )
    msi = OUT / "TGVault-x64.msi"
    run(
        WIX,
        "build",
        "-arch",
        "x64",
        "-culture",
        "es-ES",
        "-ext",
        "WixToolset.UI.wixext",
        "-intermediateFolder",
        work / "obj",
        "-d",
        "Version=" + ver,
        "-d",
        "ProductCode=" + str(product).upper(),
        "-d",
        f"License={license_path}",
        "-d",
        f"Payload={app}",
        HERE / "TGVault.wxs",
        xml,
        "-o",
        msi,
    )
    (OUT / "files.sha256").write_text(manifest, encoding="utf-8")
    (OUT / "SHA256SUMS").write_text(f"{sha(msi)}  {msi.name}\n", encoding="ascii")
    print(msi)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Usar la caché local")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 11) or sys.maxsize < 2**32:
        parser.error("Se necesita Python 3.11 o posterior para Windows x64")
    WHEELS.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        DOTNET_CLI_HOME=str(OUT),
        DOTNET_CLI_TELEMETRY_OPTOUT="1",
        DOTNET_GENERATE_ASPNET_CERTIFICATE="false",
        NUGET_PACKAGES=str(OUT / "packages"),
    )
    prepare(args.offline)
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        build(Path(directory))
