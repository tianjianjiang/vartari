import hashlib
import traceback
from collections.abc import Iterable
from pathlib import Path

import rdflib
from rdflib.plugins.parsers.notation3 import BadSyntax, SinkParser

ONTOLOGY_DIR = Path(__file__).resolve().parents[3] / "ontology"
TBOX_NAME = "memory.ttl"
DEVELOPMENT_NAME = "development.ttl"
SHAPES_NAME = "shapes.ttl"
RULES_NAME = "rules.ttl"
TBOX_NAMES = (TBOX_NAME, DEVELOPMENT_NAME)
TBOX_PATH = ONTOLOGY_DIR / TBOX_NAME
DEVELOPMENT_PATH = ONTOLOGY_DIR / DEVELOPMENT_NAME
SHAPES_PATH = ONTOLOGY_DIR / SHAPES_NAME
RULES_PATH = ONTOLOGY_DIR / RULES_NAME
ONTOLOGY_HASH_FILES = (*TBOX_NAMES, SHAPES_NAME, RULES_NAME)


def ontology_bytes(ontology_dir: Path = ONTOLOGY_DIR) -> tuple[bytes, ...]:
    return tuple((ontology_dir / name).read_bytes() for name in ONTOLOGY_HASH_FILES)


def ontology_hash_of(parts: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.hexdigest()


def ontology_hash(ontology_dir: Path = ONTOLOGY_DIR) -> str:
    return ontology_hash_of(ontology_bytes(ontology_dir))


class OntologyParseError(Exception):
    def __init__(self, file: str, line: int, detail: str) -> None:
        super().__init__(f"{file}:{line}: {detail}")
        self.file = file
        self.line = line
        self.detail = detail

    def to_json(self) -> dict[str, object]:
        return {"error": "ontology does not parse", "file": self.file, "line": self.line, "detail": self.detail}


def line_the_parser_reached(error: Exception) -> int:
    callers = [frame.f_locals.get("self") for frame, _ in traceback.walk_tb(error.__traceback__)]
    return next((caller.lines + 1 for caller in callers if isinstance(caller, SinkParser)), 1)


def parsed_into(graph: rdflib.Graph, name: str, data: bytes) -> rdflib.Graph:
    try:
        graph.parse(data=data, format="turtle")
    except BadSyntax as error:
        raise OntologyParseError(name, error.lines + 1, str(error.args[-1])) from error
    except UnicodeDecodeError as error:
        raise OntologyParseError(name, data.count(b"\n", 0, error.start) + 1, str(error)) from error
    except IndexError as error:
        raise OntologyParseError(name, len(data.splitlines()), "the file ends inside a statement") from error
    except Exception as error:
        raise OntologyParseError(name, line_the_parser_reached(error), str(error)) from error
    return graph


def tbox_of(parts: Iterable[bytes]) -> rdflib.Graph:
    graph = rdflib.Graph()
    for name, part in zip(TBOX_NAMES, parts, strict=True):
        parsed_into(graph, name, part)
    return graph


def tbox_graph(ontology_dir: Path = ONTOLOGY_DIR) -> rdflib.Graph:
    return tbox_of((ontology_dir / name).read_bytes() for name in TBOX_NAMES)
