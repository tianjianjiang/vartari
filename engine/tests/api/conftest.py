import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance.support import copied_ontology
from tests.kernel.conftest import ConsistentDl
from vartari.kernel.gate import Kernel


@pytest.fixture(scope="session")
def stub_kernel(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Kernel]:
    kernel = Kernel.open(copied_ontology(tmp_path_factory.mktemp("fixture-ontology")), dl=ConsistentDl())
    yield kernel
    kernel.close()


@pytest.fixture(scope="session")
def hermit_kernel() -> Iterator[Kernel]:
    kernel = Kernel.open()
    yield kernel
    kernel.close()


@pytest.fixture(autouse=True)
def scratch_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def git_repository(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path.resolve()
