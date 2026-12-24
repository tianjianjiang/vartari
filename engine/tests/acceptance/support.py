import json
import re
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, RDFS, BNode, Literal, Namespace, URIRef
from rdflib.exceptions import ParserError
from rdflib.namespace import PROV, SH, XSD
from rdflib.term import Node

from tests.acceptance.read_only_sqlite import read_only_connection
from vartari import api
from vartari.kernel.batch import BatchShapeError
from vartari.kernel.gate import Kernel
from vartari.ontology import ONTOLOGY_DIR, RULES_NAME, SHAPES_NAME, TBOX_NAME
from vartari.store.chain import EventKind
from vartari.store.store import Store, local_now

OM = Namespace("https://w3id.org/vartari/ontology#")
SCHEMA = Namespace("https://schema.org/")
DUL = Namespace("http://www.ontologydesignpatterns.org/ont/dul/DUL.owl#")
FIXTURE = Namespace("https://example.org/fixture#")
OA = Namespace("http://www.w3.org/ns/oa#")
Triple = tuple[Node, Node, Node]
Term = tuple[URIRef, str]
DERIVATION_TERM: Term = (PROV.wasDerivedFrom, "wasDerivedFrom")
CHANNEL_TERM: Term = (OM.channel, "channel")
INTERPRETATION_CLASSES = (
    OM.Annotation,
    OM.AssertionExtraction,
    OM.DiscourseAnnotation,
    OM.EvidenceLink,
    OM.RetractionInterpretation,
    OM.Level3Suspicion,
    OM.SuspectedEmbedding,
    OM.RevocationInterpretation,
    OM.Quote,
)
PROPERTY_DECLARATIONS = frozenset({OWL.ObjectProperty, OWL.DatatypeProperty, OWL.AnnotationProperty, RDF.Property})
ANNOTATIONS = frozenset({RDFS.label, RDFS.comment, RDFS.isDefinedBy, RDFS.seeAlso})
CONSTRAINT_KEYS = {SH.PropertyShape: SH.path, SH.SPARQLConstraint: SH.select, SH.SPARQLRule: SH.construct}
CONSTRAINT_LINKS = {SH.property: SH.PropertyShape, SH.sparql: SH.SPARQLConstraint}
VERBATIM_KINDS = frozenset({EventKind.LAYER1_UNIT})
SHACL_CHECK = "shacl"
DL_CHECK_PREFIX = "dl-level-"
MINTED_IRI = re.compile(r"urn:uuid:[0-9a-f-]{36}")
MINTED_IRI_MARK = "urn:uuid:«minted»"
INDEX_FILE = "index.db"
ONTOLOGY_FILES = "*.ttl"
UNCOPIED_ONTOLOGY_DIRS = ("sources",)
ENGINE_DIR = Path(__file__).resolve().parents[2]
REPOSITORY_DIR = ENGINE_DIR.parent
PREFIXES = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\n"
    "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"
    "PREFIX fixture: <https://example.org/fixture#>\n"
)
TASK_STATUSES = f"{PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType fixture:hasStatus . }}"
SERVICE_TO_A_CLOSED_PORT = (
    f"{PREFIXES}SELECT ?assertion WHERE {{ SERVICE <http://127.0.0.1:1/sparql> "
    "{ ?assertion om:relationshipType ?type . } }"
)
FROM_A_CLOSED_PORT = (
    f"{PREFIXES}SELECT ?assertion FROM <http://127.0.0.1:1/x.ttl> WHERE {{ ?assertion om:relationshipType ?type . }}"
)
FROM_NAMED_A_CLOSED_PORT = (
    f"{PREFIXES}SELECT ?assertion FROM NAMED <http://127.0.0.1:1/x.ttl> "
    "WHERE { ?assertion om:relationshipType ?type . }"
)
INTERPRETATION_ASK = (
    f"{PREFIXES}ASK {{ {{ ?record a ?kind . FILTER (?kind IN (%s)) }} "
    "UNION { ?extraction om:expresses ?assertion } UNION { ?quoted om:hasQuote ?quote } }"
)
FIXTURE_TBOX = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix fixture: <https://example.org/fixture#> .
fixture:Task a owl:Class .
fixture:Status a owl:Class .
fixture:hasStatus a owl:ObjectProperty , om:RelationshipType ; rdfs:domain fixture:Task ; rdfs:range fixture:Status .
fixture:potentialStatus a fixture:Status .
fixture:activeStatus a fixture:Status .
fixture:completedStatus a fixture:Status .
fixture:Approval a owl:Class ; rdfs:label "Approval" .
"""
MODEL_NAME = "fixture-model"
PROMPT_VERSION = "dialogue-act-v1"
INFORM = "Inform"
INSTRUCT = "Instruct"
DISAGREEMENT = "Disagreement"


def new_iri() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


def situation(
    assertion: str,
    sources: Iterable[str],
    relation: URIRef,
    subject: str,
    obj: Node,
    previous: str | None = None,
    channel: URIRef | None = None,
) -> rdflib.Graph:
    graph = rdflib.Graph()
    node = URIRef(assertion)
    graph.add((node, RDF.type, OM.RelationshipSituation))
    graph.add((node, OM.relationshipType, relation))
    graph.add((node, OM.relationshipSubject, URIRef(subject)))
    graph.add((node, OM.relationshipObject, obj))
    for source in sources:
        graph.add((node, PROV.wasDerivedFrom, URIRef(source)))
    if previous is not None:
        graph.add((node, OM.previousVersion, URIRef(previous)))
    if channel is not None:
        graph.add((node, OM.channel, channel))
    return graph


def typing(participant: str, classes: Iterable[URIRef]) -> rdflib.Graph:
    graph = rdflib.Graph()
    for kind in classes:
        graph.add((URIRef(participant), RDF.type, kind))
    return graph


def task_status(
    assertion: str,
    sources: Iterable[str],
    task: str,
    status: URIRef,
    previous: str | None = None,
    channel: URIRef | None = None,
) -> rdflib.Graph:
    return situation(assertion, sources, FIXTURE.hasStatus, task, status, previous, channel)


def model_output(unit: str, function: URIRef, dimension: URIRef) -> str:
    return json.dumps({"annotates": unit, "dialogueAct": str(function), "dimension": str(dimension)}, sort_keys=True)


def dialogue_act(
    annotation: str,
    unit: str,
    function: URIRef,
    dimension: URIRef = OM.taskDimension,
    channel: URIRef = OM.modelChannel,
) -> rdflib.Graph:
    graph = rdflib.Graph()
    node = URIRef(annotation)
    call = BNode()
    graph.add((node, RDF.type, OM.DiscourseAnnotation))
    graph.add((node, OM.annotates, URIRef(unit)))
    act = BNode()
    graph.add((node, OM.dialogueAct, act))
    graph.add((act, RDF.type, function))
    graph.add((node, OM.dimension, dimension))
    graph.add((node, OM.channel, channel))
    graph.add((node, OM.contentAddress, api.sha256_address(model_output(unit, function, dimension))))
    graph.add((node, OM.ingestionTime, Literal(local_now(), datatype=XSD.dateTime)))
    graph.add((node, PROV.wasGeneratedBy, call))
    graph.add((call, RDF.type, OM.ModelCall))
    graph.add((call, OM.modelName, Literal(MODEL_NAME)))
    graph.add((call, OM.promptVersion, Literal(PROMPT_VERSION)))
    return graph


def function_classes(graph: rdflib.Graph, names: Iterable[str]) -> dict[str, list[URIRef]]:
    return {name: [OM[name]] if (OM[name], RDF.type, OWL.Class) in graph else [] for name in names}


def function_class(graph: rdflib.Graph, name: str) -> URIRef:
    found = function_classes(graph, [name])[name]
    if len(found) != 1:
        pytest.fail(f"the ontology declares no communicative-function class {OM[name].n3()} as an owl:Class")
    return found[0]


def function_query(name: str) -> str:
    return f"{PREFIXES}SELECT ?annotation WHERE {{ ?annotation om:dialogueAct ?act . ?act a om:{name} . }}"


def annotation_answers(rows: Iterable[dict]) -> dict[str, tuple[str | None, str | None, str | None]]:
    return {row["annotation"]: (row.get("annotates"), row.get("dialogueAct"), row.get("channel")) for row in rows}


def query_rows(kernel: Kernel, store: Store, sparql: str) -> list[dict] | str:
    try:
        return api.query_answers(kernel, store, sparql).rows
    except ValueError as error:
        return f"the typed query was refused: {error}"


def batch(*graphs: rdflib.Graph) -> rdflib.Graph:
    union = rdflib.Graph()
    for graph in graphs:
        union += graph
    return union


def turtle(graph: rdflib.Graph) -> str:
    return graph.serialize(format="turtle")


def propose(kernel: Kernel, store: Store, graph: rdflib.Graph) -> api.ProposeResult:
    try:
        return api.propose_turtle(kernel, store, turtle(graph))
    except BatchShapeError as error:
        pytest.fail(f"the batch was refused before the gate gave a verdict: {error}")


def answered(rows: Iterable[dict]) -> dict[str, tuple[frozenset[str], str | None]]:
    return {row["assertion"]: (frozenset(row["sources"]), row["channel"]) for row in rows}


def record_reasons(payload: dict, record: str) -> list[dict]:
    return [reason for reason in payload["reasons"] if reason["record"] == record]


def shacl_reasons(payload: dict, record: str) -> list[dict]:
    return [reason for reason in record_reasons(payload, record) if reason["check"] == SHACL_CHECK]


def reason_texts(reasons: Iterable[dict]) -> set[str]:
    return {MINTED_IRI.sub(MINTED_IRI_MARK, reason["detail"]) for reason in reasons}


def naming_rejections(payload: dict, record: str, local_name: str) -> list[dict]:
    return [reason for reason in shacl_reasons(payload, record) if local_name in reason["detail"]]


def derivation_rejections(payload: dict, record: str) -> list[dict]:
    return naming_rejections(payload, record, "wasDerivedFrom")


def channel_rejections(payload: dict, record: str) -> list[dict]:
    return [reason for reason in shacl_reasons(payload, record) if "channel" in reason["detail"].lower()]


def dl_rejections(payload: dict) -> list[dict]:
    return [reason for reason in payload["reasons"] if reason["check"].startswith(DL_CHECK_PREFIX)]


def content_graph(record: str, content: bytes) -> rdflib.Graph:
    try:
        return rdflib.Graph().parse(data=content.decode("utf-8"), format="nt")
    except (UnicodeDecodeError, ParserError) as error:
        pytest.fail(f"the content of record {record} is not N-Triples, so it cannot be scanned: {error}")


def written_graph(store: Store, after_seq: int = 0) -> rdflib.Graph:
    graph = rdflib.Graph()
    for entry in store.entries():
        if entry.seq <= after_seq or entry.content_sha256 is None or entry.kind in VERBATIM_KINDS:
            continue
        content = store.content(entry.content_sha256)
        if content is None:
            pytest.fail(f"the content of record {entry.record_iri} is missing, so it cannot be scanned")
        graph += content_graph(entry.record_iri, content)
    return graph


def written_records(store: Store, after_seq: int) -> set[str]:
    return {entry.record_iri for entry in store.entries() if entry.seq > after_seq and entry.record_iri}


def index_graph(root: Path, records: set[str] | None = None) -> rdflib.Graph:
    with read_only_connection(root / INDEX_FILE) as connection:
        rows = connection.execute("SELECT record_iri, s, p, o FROM triples").fetchall()
    lines = "".join(f"{s} {p} {o} .\n" for record, s, p, o in rows if records is None or record in records)
    return rdflib.Graph().parse(data=lines, format="nt")


def holds_interpretation(graph: rdflib.Graph) -> bool:
    kinds = ", ".join(kind.n3() for kind in INTERPRETATION_CLASSES)
    return bool(graph.query(INTERPRETATION_ASK % kinds).askAnswer)


def interpretation_findings(store: Store, root: Path, after_seq: int = 0) -> dict[str, object]:
    records = None if after_seq == 0 else written_records(store, after_seq)
    return {
        "entry content": holds_interpretation(written_graph(store, after_seq)),
        "index": holds_interpretation(index_graph(root, records)),
        "entry kinds": [
            entry.record_iri
            for entry in store.entries()
            if entry.seq > after_seq and entry.kind is EventKind.ANNOTATION
        ],
    }


NO_INTERPRETATION = {"entry content": False, "index": False, "entry kinds": []}


def appended(path: Path, extra_turtle: str) -> None:
    with path.open("a", encoding="utf-8") as target:
        target.write("\n" + extra_turtle)


def copied_ontology(directory: Path) -> Path:
    copy = directory / "ontology"
    shutil.copytree(ONTOLOGY_DIR, copy, ignore=shutil.ignore_patterns(*UNCOPIED_ONTOLOGY_DIRS))
    appended(copy / TBOX_NAME, FIXTURE_TBOX)
    return copy


def ontology_with(directory: Path, extra_turtle: str) -> Path:
    copy = copied_ontology(directory)
    appended(copy / TBOX_NAME, extra_turtle)
    return copy


def ontology_with_shapes(directory: Path, extra_turtle: str) -> Path:
    copy = copied_ontology(directory)
    appended(copy / SHAPES_NAME, extra_turtle)
    return copy


def ontology_with_rules(directory: Path, rules_turtle: str) -> Path:
    copy = copied_ontology(directory)
    (copy / RULES_NAME).write_text(rules_turtle, encoding="utf-8")
    return copy


def blank_closure(graph: rdflib.Graph, start: Node) -> set[tuple[Node, Node, Node]]:
    triples = set()
    pending = [start] if isinstance(start, BNode) else []
    seen: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        for triple in graph.triples((node, None, None)):
            triples.add(triple)
            if isinstance(triple[2], BNode):
                pending.append(triple[2])
    return triples


def mentions(triples: Iterable[Triple], term: URIRef, local_name: str) -> bool:
    return any(
        node == term or (isinstance(node, Literal) and local_name in str(node)) for triple in triples for node in triple
    )


def constraint_kinds(graph: rdflib.Graph, node: Node) -> set[URIRef]:
    stated = {
        kind for kind, key in CONSTRAINT_KEYS.items() if (node, RDF.type, kind) in graph or (node, key, None) in graph
    }
    linked = {kind for link, kind in CONSTRAINT_LINKS.items() if (None, link, node) in graph}
    return stated | linked


def graph_nodes(graph: rdflib.Graph) -> set[Node]:
    return set(graph.subjects()) | set(graph.objects())


def named_constraints(graph: rdflib.Graph) -> set[URIRef]:
    return {node for node in graph_nodes(graph) if isinstance(node, URIRef) and constraint_kinds(graph, node)}


def malformed_constraints(graph: rdflib.Graph) -> list[str]:
    return sorted(
        f"{node.n3()} is a {kind.n3()} without {CONSTRAINT_KEYS[kind].n3()}"
        for node in graph_nodes(graph)
        for kind in constraint_kinds(graph, node)
        if (node, CONSTRAINT_KEYS[kind], None) not in graph
    )


def node_closure(graph: rdflib.Graph, node: URIRef) -> set[Triple]:
    triples = set(graph.triples((node, None, None)))
    return triples.union(*(blank_closure(graph, obj) for _, _, obj in triples))


def statement_units(graph: rdflib.Graph) -> list[tuple[Triple | URIRef | None, set[Triple]]]:
    named = named_constraints(graph)
    units: list[tuple[Triple | URIRef | None, set[Triple]]] = [
        (triple, {triple, *blank_closure(graph, triple[2])})
        for triple in graph
        if not isinstance(triple[0], BNode) and triple[0] not in named
    ]
    units += [(node, node_closure(graph, node)) for node in named]
    roots = {node for node in graph.subjects() if isinstance(node, BNode)} - set(graph.objects())
    return units + [(None, blank_closure(graph, root)) for root in roots]


def kept_path(graph: rdflib.Graph, shape: Node, terms: set[URIRef]) -> set[Triple]:
    paths = set(graph.objects(shape, SH.path))
    if not paths & terms:
        return set()
    return {*((shape, SH.path, path) for path in paths), *graph.triples((shape, RDF.type, None))}


def allowance(graph: rdflib.Graph, root: Triple | URIRef | None, unit: set[Triple], terms: set[URIRef]) -> set[Triple]:
    if root is None:
        return set()
    if isinstance(root, URIRef):
        return kept_path(graph, root, terms)
    subject, predicate, obj = root
    if predicate == SH.ignoredProperties:
        return unit
    if subject in terms and (predicate in ANNOTATIONS or (predicate == RDF.type and obj in PROPERTY_DECLARATIONS)):
        return unit
    kept = kept_path(graph, obj, terms) if predicate == SH.property else set()
    return {root, *kept} if kept else set()


def without_rules(graph: rdflib.Graph, terms: Iterable[Term]) -> rdflib.Graph:
    named = list(terms)
    kept = rdflib.Graph()
    for prefix, namespace in graph.namespaces():
        kept.bind(prefix, namespace)
    doomed: set[Triple] = set()
    removed: set[Node] = set()
    for root, unit in statement_units(graph):
        if all(mentions(unit, term, local_name) for term, local_name in named):
            allowed = allowance(graph, root, unit, {term for term, _ in named})
            doomed |= unit - allowed
            if isinstance(root, URIRef) and not allowed:
                removed.add(root)
    doomed |= {triple for triple in graph if triple[2] in removed}
    for triple in graph:
        if triple not in doomed:
            kept.add(triple)
    return kept


def ontology_without(directory: Path, terms: Iterable[Term]) -> Path:
    named = list(terms)
    copy = copied_ontology(directory)
    stripped = rdflib.Graph()
    for path in sorted(copy.glob(ONTOLOGY_FILES)):
        graph = without_rules(rdflib.Graph().parse(path, format="turtle"), named)
        path.write_text(turtle(graph), encoding="utf-8")
        stripped += graph
    malformed = malformed_constraints(stripped)
    if malformed:
        pytest.fail(f"the control strip left malformed shapes, so it cannot decide the result: {malformed}")
    return copy


def ontology_without_axiom(directory: Path, axiom: Triple) -> Path:
    copy = copied_ontology(directory)
    removed = 0
    for path in sorted(copy.glob(ONTOLOGY_FILES)):
        graph = rdflib.Graph().parse(path, format="turtle")
        if axiom in graph:
            graph.remove(axiom)
            path.write_text(turtle(graph), encoding="utf-8")
            removed += 1
    if removed == 0:
        subject, predicate, obj = axiom
        pytest.fail(
            f"the ontology states no {subject.n3()} {predicate.n3()} {obj.n3()}, so the control removes nothing"
        )
    return copy
