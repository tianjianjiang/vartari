import importlib.metadata
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import vartari
import vartari.cli

ENGINE_DIR = Path(__file__).resolve().parents[1]


def test_should_import_vartari_from_src_when_the_project_is_installed() -> None:
    package_dir = Path(vartari.__file__).resolve().parent
    assert package_dir == ENGINE_DIR / "src" / "vartari"
    assert (package_dir / "py.typed").is_file()


def test_should_register_the_vartari_console_script_when_the_project_is_installed() -> None:
    scripts = importlib.metadata.entry_points(group="console_scripts", name="vartari")
    assert [script.value for script in scripts] == ["vartari.cli:main"]


def test_should_exit_zero_when_the_console_script_prints_help() -> None:
    script = shutil.which("vartari", path=str(Path(sys.executable).parent))
    assert script is not None
    completed = subprocess.run([script, "--help"], capture_output=True, text=True, check=False)
    assert completed.returncode == 0
    assert completed.stdout.startswith("usage: vartari")


def test_should_raise_system_exit_zero_when_main_is_asked_for_help() -> None:
    with pytest.raises(SystemExit) as raised:
        vartari.cli.main(["--help"])
    assert raised.value.code == 0


def test_should_return_zero_when_main_runs_without_arguments() -> None:
    assert vartari.cli.main([]) == 0
