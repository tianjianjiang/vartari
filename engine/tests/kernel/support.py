import functools
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple

import rdflib
from rdflib import Namespace

from vartari.ontology import ONTOLOGY_DIR

OM = Namespace("https://w3id.org/vartari/ontology#")
PROV = Namespace("http://www.w3.org/ns/prov#")
EX = Namespace("https://w3id.org/vartari/example#")
EXPECTED_DL_CONTROLS = 101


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
