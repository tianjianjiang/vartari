import functools
import hashlib
import subprocess
import tempfile
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import rdflib
from rdflib import OWL, RDF, RDFS, BNode, Literal, Namespace, URIRef
from rdflib.term import Node

from tests.store.support import ONTOLOGY_SHA256, USER_IRI, TickingClock, opaque_iri, record_check
from vartari.kernel.gate import Kernel
from vartari.ontology import ONTOLOGY_DIR
from vartari.store.chain import EventKind, Verdict
from vartari.store.store import Store

OM = Namespace("https://w3id.org/vartari/ontology#")
PROV = Namespace("http://www.w3.org/ns/prov#")
EX = Namespace("https://w3id.org/vartari/example#")
EXAMPLE_PATH = ONTOLOGY_DIR / "fixtures" / "example.ttl"
INVALID_PATH = ONTOLOGY_DIR / "fixtures" / "shacl-invalid.ttl"
EXPECTED_DL_CONTROLS = 102
KERNEL_ONLY_ROOTS = (OM.KernelRecord, OM.StateTransition)
LAYER_ROOTS = (
    (OM.DiscourseUnit, EventKind.LAYER1_UNIT),
    (OM.Annotation, EventKind.ANNOTATION),
    (OM.Assertion, EventKind.ONTOLOGY_ASSERTION),
)


def open_kernel_store(root: Path, kernel: Kernel) -> Store:
    return Store.open(root, USER_IRI, index_factory=kernel.index_factory, clock=TickingClock())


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


def subclasses_of(tbox: rdflib.Graph, root: URIRef) -> set[URIRef]:
    found = {root}
    frontier = [root]
    while frontier:
        current = frontier.pop()
        for child in tbox.subjects(RDFS.subClassOf, current):
            if isinstance(child, URIRef) and child not in found:
                found.add(child)
                frontier.append(child)
    return found


def blank_closure(graph: rdflib.Graph, start: Node) -> set[Node]:
    pending = [start]
    seen: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        pending.extend(obj for obj in graph.objects(node, None) if isinstance(obj, BNode))
    return seen


@dataclass(frozen=True)
class ExampleRecord:
    name: str
    kind: EventKind
    iri: str
    graph: rdflib.Graph


@dataclass(frozen=True)
class ExampleSplit:
    context: rdflib.Graph
    records: tuple[ExampleRecord, ...]
    texts: dict[str, str]


def unit_text(name: str, length: int) -> str:
    seed = f"Unit {name} says what the user typed in the example conversation. "
    return (seed * (length // len(seed) + 2))[: max(length, len(seed))]


def record_kind(tbox: rdflib.Graph, graph: rdflib.Graph, node: Node) -> EventKind | None:
    types = set(graph.objects(node, RDF.type))
    for root, kind in LAYER_ROOTS:
        if types & subclasses_of(tbox, root):
            return kind
    return None


def local_name(node: Node) -> str:
    return str(node).rsplit("#", 1)[-1]


def renamed_graph(example: rdflib.Graph, subjects: set[Node], renamed: dict[Node, Node]) -> rdflib.Graph:
    graph = rdflib.Graph()
    for subject in subjects:
        for _, predicate, obj in example.triples((subject, None, None)):
            graph.add((renamed.get(subject, subject), predicate, renamed.get(obj, obj)))
    return graph


def refreshed_fragment_hashes(graph: rdflib.Graph, texts: dict[str, str]) -> None:
    for quote in list(graph.subjects(RDF.type, OM.Quote)):
        text = texts.get(str(graph.value(quote, OM.ofUnit)))
        if text is None:
            continue
        start = int(graph.value(quote, OM.startOffset).toPython())
        end = int(graph.value(quote, OM.endOffset).toPython())
        digest = hashlib.sha256(text[start:end].encode("utf-8")).hexdigest()
        graph.set((quote, OM.fragmentHash, Literal(f"sha256:{digest}")))


def split_example(tbox: rdflib.Graph, order: Iterable[str]) -> ExampleSplit:
    example = rdflib.Graph().parse(EXAMPLE_PATH, format="turtle")
    record_classes = subclasses_of(tbox, OM.Record)
    record_nodes = {
        subject
        for subject, obj in example.subject_objects(RDF.type)
        if isinstance(subject, URIRef) and obj in record_classes
    }
    kinds = {node: record_kind(tbox, example, node) for node in record_nodes}
    layered = {node for node, kind in kinds.items() if kind is not None}
    dropped = (
        record_nodes
        - layered
        - {node for node in record_nodes if OM.DiscourseRecord in example.objects(node, RDF.type)}
    )
    renamed: dict[Node, Node] = {node: URIRef(opaque_iri(f"example-{local_name(node)}")) for node in layered}
    ends: dict[str, int] = {}
    for quote in example.subjects(RDF.type, OM.Quote):
        unit, end = example.value(quote, OM.ofUnit), example.value(quote, OM.endOffset)
        ends[str(renamed.get(unit, unit))] = max(ends.get(str(renamed.get(unit, unit)), 0), int(end.toPython()))
    texts = {
        str(renamed[node]): unit_text(local_name(node), ends.get(str(renamed[node]), 0))
        for node in layered
        if kinds[node] is EventKind.LAYER1_UNIT
    }
    owned: set[Node] = set()
    records: dict[str, ExampleRecord] = {}
    for node in layered:
        subjects = blank_closure(example, node)
        owned |= subjects
        graph = renamed_graph(example, subjects, renamed)
        refreshed_fragment_hashes(graph, texts)
        kind = kinds[node]
        assert kind is not None
        records[local_name(node)] = ExampleRecord(local_name(node), kind, str(renamed[node]), graph)
    for node in dropped:
        owned |= blank_closure(example, node)
    context_subjects = {subject for subject in example.subjects() if subject not in owned}
    context = renamed_graph(example, context_subjects, renamed)
    ordered = tuple(records[name] for name in order if name in records)
    return ExampleSplit(context=context, records=ordered, texts=texts)


def record_iri_of(split: ExampleSplit, name: str) -> str:
    return next(record.iri for record in split.records if record.name == name)


def without_header(graph: rdflib.Graph) -> rdflib.Graph:
    copy = rdflib.Graph()
    for triple in graph:
        if (triple[0], RDF.type, OWL.Ontology) not in graph:
            copy.add(triple)
    return copy


def uuid_iri(name: str) -> str:
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'urn:vartari-kernel-test:' + name)}"
