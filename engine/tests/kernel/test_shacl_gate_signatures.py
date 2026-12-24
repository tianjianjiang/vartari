import importlib.util
import re
from types import ModuleType

import pyshacl

from vartari.ontology import ONTOLOGY_DIR

BLANK_LABEL = re.compile(r"\bn[0-9a-f]{32,}\b")


def shacl_gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("shacl_gate", ONTOLOGY_DIR / "shacl_gate.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def comparable(results: dict) -> dict:
    return {
        focus: sorted((shape, BLANK_LABEL.sub("_:b", detail)) for shape, detail in found)
        for focus, found in results.items()
    }


def test_should_render_the_same_signatures_as_validate_when_a_caller_passes_its_own_report() -> None:
    gate = shacl_gate()
    paths = [gate.EXAMPLE, gate.INVALID]
    shapes = gate.graph_of([gate.SHAPES])
    data = gate.graph_of([*gate.TBOX_FILES, *paths])
    _, report, _ = pyshacl.validate(data, shacl_graph=shapes, inference="none", advanced=True)
    conforms, expected = gate.validate(paths)
    rendered = gate.signatures(report, shapes, data)
    assert conforms is False
    assert comparable(rendered) == comparable(expected)
    assert len(rendered) >= len(gate.declared_bad_nodes())
