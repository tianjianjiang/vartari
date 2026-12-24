import functools
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple

import rdflib
from rdflib import Namespace

from tests.store.support import ONTOLOGY_SHA256, opaque_iri, record_check
from vartari.ontology import ONTOLOGY_DIR
from vartari.store.chain import EventKind, Verdict
from vartari.store.store import Store

OM = Namespace("https://w3id.org/vartari/ontology#")
PROV = Namespace("http://www.w3.org/ns/prov#")
EX = Namespace("https://w3id.org/vartari/example#")
EXPECTED_DL_CONTROLS = 101


def nt_bytes(graph: rdflib.Graph) -> bytes:
    text = graph.serialize(format="nt", encoding="utf-8").decode("utf-8")
    return "".join(f"{line}\n" for line in sorted(line for line in text.splitlines() if line.strip())).encode()


def turtle_graph(text: str) -> rdflib.Graph:
    prefixes = (
        "@prefix om: <https://w3id.org/vartari/ontology#> .\n"
        "@prefix prov: <http://www.w3.org/ns/prov#> .\n"
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
        "@prefix ex: <https://w3id.org/vartari/example#> .\n"
        "@prefix ctl: <https://w3id.org/vartari/dl-control#> .\n"
    )
    return rdflib.Graph().parse(data=prefixes + text, format="turtle")


def seed_accepted(store: Store, name: str, graph: rdflib.Graph) -> str:
    record_iri = opaque_iri(f"kernel-seed-{name}")
    store._append(EventKind.ONTOLOGY_ASSERTION, record_iri, nt_bytes(graph))
    record_check(store, opaque_iri(f"kernel-seed-check-{name}"), record_iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)
    return record_iri


def append_pending(store: Store, name: str, graph: rdflib.Graph) -> str:
    record_iri = opaque_iri(f"kernel-pending-{name}")
    store._append(EventKind.ONTOLOGY_ASSERTION, record_iri, nt_bytes(graph))
    return record_iri


class DlControl(NamedTuple):
    name: str
    outcome: str
    turtle: str


@functools.cache
def dl_controls() -> tuple[DlControl, ...]:
    with tempfile.TemporaryDirectory(prefix="vartari-dl-controls-") as folder:
        subprocess.run(
            ["python3", "-I", "make_dl_fixtures.py", folder],
            cwd=ONTOLOGY_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        listing = (Path(folder) / "controls.tsv").read_text(encoding="utf-8")
        rows = [line.split("\t") for line in listing.splitlines()]
        return tuple(
            DlControl(Path(path).name, outcome, Path(path).read_text(encoding="utf-8")) for path, outcome, _, _ in rows
        )
