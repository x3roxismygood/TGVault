import hashlib
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Requiere cmd.exe")
def test_launcher_updates_only_after_a_successful_install(tmp_path):
    project = Path(__file__).resolve().parents[1]
    shutil.copy(project / "TGVault.cmd", tmp_path)
    (tmp_path / "drive").mkdir()
    if (project / "drive/install.py").exists():
        shutil.copy(project / "drive/install.py", tmp_path / "drive")
    (tmp_path / "drive/__main__.py").write_text("print('ok')")
    venv.create(tmp_path / ".venv", with_pip=False)
    marker = tmp_path / ".venv/td-installed"
    marker.touch()
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("demo==1")
    pip = tmp_path / "pip.py"
    pip.write_text("raise SystemExit(1)")

    def launch():
        return subprocess.run(
            ["cmd.exe", "/d", "/c", "TGVault.cmd", "--help"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={**os.environ, "PYTHONPATH": ""},
            timeout=30,
            check=False,
        )

    assert launch().returncode != 0
    assert not marker.read_bytes()
    pip.write_text("print('installed')")
    assert b"installed" in launch().stdout
    assert (
        marker.read_text().strip()
        == hashlib.sha256(requirements.read_bytes()).hexdigest()
    )
    result = launch()
    assert (
        result.returncode == 0
        and b"ok" in result.stdout
        and b"installed" not in result.stdout
    )
    requirements.write_text("demo==2")
    assert b"installed" in launch().stdout


@pytest.mark.parametrize("version,bits", [((3, 10), 64), ((3, 11), 32)])
def test_python_requirements(version, bits):
    from drive.install import check_python

    with pytest.raises(SystemExit, match="3.11.*64 bits"):
        check_python(version, bits)
