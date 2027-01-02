"""Compara dos distribuciones sin reemplazar los archivos de la instalación."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from drive import compat
from drive.browser import LOCALES, read_asset, render_page
from drive.i18n import LANGUAGES

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = [
    "test_tgvault.py",
    "test_ui.py::test_rotate_and_logout",
    "test_ui.py::test_folders_search_restore_and_copy",
    "test_ui.py::test_ui_routes_and_avatar",
    "test_compat.py::test_api",
    "test_about.py::test_private_diagnostics",
]
BROWSERS = [
    "test_browser.py",
    "test_form_focus.py",
    "test_integrity_browser.py",
    "test_about_browser.py",
]


def inspect_ui(archive, report):
    report["version"] = compat.version(archive)
    if len(set(archive.namelist())) != len(archive.infolist()):
        raise ValueError("ZIP con rutas duplicadas")
    if sum(f.file_size for f in archive.infolist()) > 512 * 1024**2:
        raise ValueError("El ZIP supera el presupuesto de 512 MiB de la validación")
    damaged = archive.testzip()
    if damaged:
        raise ValueError(f"CRC incorrecto en {damaged}")
    shell = archive.read("index.html")
    main = compat.entry_script(shell)
    prefix = "assets/test/"
    html, _ = render_page(shell, prefix, "{homeRoutes}", "TGVault", b"")
    for path in re.findall(rb'(?:src|href)="/(assets/[^"]+)"', shell):
        archive.getinfo(path.decode())
    for name in ("sw.js", "pdfviewer.html"):
        archive.getinfo(name)
    if b"{siteScript}" in html or b"/brand/vault.js?v=" not in html:
        raise ValueError("index.html no carga el cliente de TGVault")
    for locale in LANGUAGES:
        for namespace in ("application", "common", "markdown_editor"):
            path = f"locales/{locale}/{namespace}.json"
            if path not in LOCALES:
                archive.getinfo(path)
            json.loads(read_asset(archive, path, prefix))

    def bundle(component):
        files = [
            p
            for p in archive.namelist()
            if p.startswith("assets/" + component + "-") and p.endswith(".js")
        ]
        if len(files) != 1:
            raise ValueError(f"Se esperaba un módulo {component}, hay {len(files)}")
        return files[0]

    for path, required, optional in (
        (
            main,
            [
                b'="tgvault://"',
                b"window.tgvUpload",
                b"window.tgvDownload",
                b"window.tgvLanguage",
                b"tgv-otp",
                b"tgvIntegrityCall",
                b"X-TGV-Stream",
            ],
            [
                b"tgv-empty-upload",
                b"tgvault.protection",
                b"tgvBadge",
                b"tgvAboutCall",
                b"window.tgvVerify",
            ],
        ),
        (bundle("Pages"), [b"tgv-privacy"], [b"tgv-about"]),
        (bundle("Editor"), [b'"tgvault:"'], []),
        (
            bundle("FrameManagerBundle"),
            [b"tgvTransfers.rows"],
            [b"sidebar_bottom", b"data-tgv-new", b"tgv-delete-option"],
        ),
        ("assets/pdfjs/pdf.mjs", [b"window.parent.fetch("], []),
    ):
        content = read_asset(archive, path, prefix)
        for key in required + optional:
            if key not in content:
                report["errors" if key in required else "warnings"].append(
                    f"{path}: falta {key.decode()}"
                )


def exercise(path, report):
    # La candidata se copia como ZIP, nunca se extrae sobre el proyecto.
    with tempfile.TemporaryDirectory(prefix="tgvault-ui-") as directory:
        root = Path(directory)
        for pattern in (
            "drive/**/*.py",
            "drive/**/*.html",
            "drive/**/*.css",
            "drive/**/*.js",
            "drive/**/*.mjs",
            "drive/*locales/*.json",
            "drive/locales/*/*.json",
            "Design/*.svg",
            "Design/*.png",
            "Design/*.ico",
            "tests/*.py",
            "pytest.ini",
            "tools/check_cloudreve.py",
            "requirements.txt",
            "LICENSE",
            "webcrypto/NOTICE",
            "vendor/cloudreve-ui/LICENSE",
        ):
            for source in ROOT.glob(pattern):
                dst = root / source.relative_to(ROOT)
                dst.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(source, dst)
        shutil.copyfile(path, root / "vendor/cloudreve-ui/web.zip")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("TD_", "PYTEST_")) and k != "TEST_INDEX"
        }
        env["TD_HOME"] = str(root / "state")
        env["TD_KEY_DIR"] = str(root / "keys")
        for group, files in (("contratos", CONTRACTS), ("navegadores", BROWSERS)):
            xml = root / f"{group}.xml"
            cmd = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--tb=no",
                "--maxfail=3",
                "--basetemp",
                str(root / group),
                "--junitxml",
                str(xml),
                *("tests/" + name for name in files),
            ]
            run = subprocess.run(
                cmd, check=False, cwd=root, env=env, stdout=subprocess.DEVNULL
            )
            if not xml.exists():
                report["pending"].append(
                    f"{group}: pytest terminó sin informe ({run.returncode})"
                )
                continue
            cases = ET.parse(xml).findall(".//testcase")
            skipped = sum(c.find("skipped") is not None for c in cases)
            failed = [
                c.get("name")
                for c in cases
                if c.find("failure") is not None or c.find("error") is not None
            ]
            report[group] = {"total": len(cases), "omitidas": skipped, "fallos": failed}
            if failed:
                report["errors"].append(f"{group}: fallaron {', '.join(failed)}")
            elif not cases or skipped or run.returncode:
                report["pending"].append(f"{group}: pruebas incompletas")


def check(path, run=False):
    result = {"errors": [], "warnings": [], "pending": []}
    try:
        with path.open("rb") as f:
            result["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
        with zipfile.ZipFile(path) as archive:
            inspect_ui(archive, result)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, RuntimeError) as exc:
        result["errors"].append(str(exc))
    if not result["errors"]:
        if run:
            exercise(path, result)
        else:
            result["pending"].append("Faltan pruebas de contratos y navegador (--run)")
    result["estado"] = (
        "Incompatible"
        if result["errors"]
        else "Pendiente de verificación"
        if result["pending"]
        else "Compatible con advertencias"
        if result["warnings"]
        else "Compatible"
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument(
        "--run",
        action="store_true",
        help="Ejecutar pruebas con una distribución de confianza",
    )
    parser.add_argument(
        "--output", type=Path, help="Guardar el informe en un archivo JSON nuevo"
    )
    args = parser.parse_args()
    stable = check(compat.WEB, args.run)
    candidate = (
        stable if args.zip.resolve() == compat.WEB else check(args.zip, args.run)
    )
    result = {"estable": stable, "candidata": candidate}
    result["nuevos_problemas"] = sorted(
        set(candidate["errors"] + candidate["warnings"])
        - set(stable["errors"] + stable["warnings"])
    )
    data = json.dumps(result, indent=2, ensure_ascii=False)
    print(data)
    if args.output:
        with args.output.open("x", encoding="utf-8") as file:
            file.write(data + "\n")
    return (
        1
        if any(r["errors"] for r in (stable, candidate))
        else 2
        if stable["pending"] or candidate["pending"]
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
