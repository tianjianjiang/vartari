import importlib.metadata
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import vartari
import vartari.cli

ENGINE_DIR = Path(__file__).resolve().parents[1]
ENGINE_MODULES = (
    "vartari",
    "vartari.api",
    "vartari.cli",
    "vartari.hashing",
    "vartari.ontology",
    "vartari.store",
    "vartari.store.store",
    "vartari.kernel",
    "vartari.kernel.hermit_client",
    "vartari.kernel.khop",
    "vartari.kernel.read_paths",
    "vartari.kernel.scope",
    "vartari.kernel.shacl_warm",
    "vartari.kernel.terms",
    "vartari.kernel.classifier",
    "vartari.kernel.deadline",
    "vartari.kernel.gate",
    "vartari.kernel.index_view",
    "vartari.kernel.out_of_graph",
    "vartari.kernel.report",
    "vartari.kernel.scopes",
    "vartari.kernel.tbox",
    "vartari.store.closure",
)


def test_should_import_vartari_from_src_when_the_project_is_installed() -> None:
    package_dir = Path(vartari.__file__).resolve().parent
    assert package_dir == ENGINE_DIR / "src" / "vartari"
    assert (package_dir / "py.typed").is_file()


def test_should_not_import_dbos_when_engine_modules_are_imported() -> None:
    imports = "; ".join(f"import {module}" for module in ENGINE_MODULES)
    probe = f"import sys; {imports}; print(sorted(m for m in sys.modules if m == 'dbos' or m.startswith('dbos.')))"
    completed = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, cwd=ENGINE_DIR, check=True
    )
    assert completed.stdout.strip() == "[]"


def test_should_import_dbos_when_the_replay_module_is_imported() -> None:
    probe = "import sys; import vartari.replay; print('dbos' in sys.modules)"
    completed = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, cwd=ENGINE_DIR, check=True
    )
    assert completed.stdout.strip() == "True"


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
