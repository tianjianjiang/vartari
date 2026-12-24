import importlib.util
import tempfile
from pathlib import Path
from types import ModuleType

import owlready2
import pytest

from tests.acceptance.support import REPOSITORY_DIR

CHECK_PATH = REPOSITORY_DIR / "ontology/check.py"
TBOX = "<urn:test:a> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://www.w3.org/2002/07/owl#Class> .\n"
FOREIGN_FILE = "foreign.owl"


def gate_check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gate_check", CHECK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_should_give_hermit_an_input_directory_holding_no_foreign_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared-temporary"
    shared.mkdir()
    (shared / FOREIGN_FILE).write_text("", encoding="utf-8")
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    tbox = tmp_path / "tbox.ttl"
    tbox.write_text(TBOX, encoding="utf-8")
    seen: list[set[str]] = []

    def listing(*args: object, **kwargs: object) -> None:
        seen.append({path.name for path in Path(tempfile.gettempdir()).iterdir()})

    monkeypatch.setattr(owlready2, "sync_reasoner_hermit", listing)
    assert gate_check().run_hermit([str(tbox)]) == 0
    assert [FOREIGN_FILE in names for names in seen] == [False]
    assert [path.name for path in shared.iterdir()] == [FOREIGN_FILE]
    assert tempfile.tempdir == str(shared)
