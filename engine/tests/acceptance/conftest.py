import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance.support import copied_ontology
from vartari.kernel.gate import Kernel

TIME_LIMIT_BEFORE_ANY_CHECK_S = 1e-6


@pytest.fixture(scope="session")
def fixture_ontology(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return copied_ontology(tmp_path_factory.mktemp("fixture-ontology"))


@pytest.fixture(scope="session")
def kernel(fixture_ontology: Path) -> Iterator[Kernel]:
    opened = Kernel.open(fixture_ontology)
    yield opened
    opened.close()


@pytest.fixture(scope="session")
def impatient_kernel(fixture_ontology: Path) -> Iterator[Kernel]:
    opened = Kernel.open(fixture_ontology, time_limit_s=TIME_LIMIT_BEFORE_ANY_CHECK_S)
    yield opened
    opened.close()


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


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    return git_repository(tmp_path / "repo")
