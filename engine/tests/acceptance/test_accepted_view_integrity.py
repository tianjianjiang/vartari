"""Acceptance tests: the accepted view conforms to the ontology at all times.

(a) after any operation sequence the design allows, the accepted view conforms and later user writes are accepted;
(b) a record appended to the ledger without the gate stays pending and never reaches the accepted view;
(c) validation finds corruption already stored.
"""

import sqlite3
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import RDF, Namespace, URIRef

from tests.acceptance.read_only_sqlite import read_only_connection
from tests.acceptance.support import OM
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.kernel.index_view import TermCodec
from vartari.kernel.shacl_warm import full_validation
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.ntriples import parse_ntriples
from vartari.store.states import RecordState
from vartari.store.store import Store, canonical_graph_body, local_now

PROV = Namespace("http://www.w3.org/ns/prov#")
SESSION = "integrity"
USER = api.STORE_USER_IRI
PATIENT_TIME_LIMIT_S = 60.0
ACCEPTED_TRIPLES_SQL = (
    "SELECT t.s, t.p, t.o FROM triples t "
    "LEFT JOIN owned_records w ON w.record_iri = t.record_iri "
    "JOIN record_states r ON r.record_iri = COALESCE(w.owner, t.record_iri) "
    "WHERE r.state = 'accepted'"
)
Sequence = Callable[[Kernel, Store, Path], str]


@pytest.fixture(scope="module")
def patient_kernel(fixture_ontology: Path) -> Iterator[Kernel]:
    opened = Kernel.open(fixture_ontology, time_limit_s=PATIENT_TIME_LIMIT_S)
    yield opened
    opened.close()


def accepted_view(store: Store, kernel: Kernel) -> rdflib.Graph:
    store.settle()
    codec = TermCodec()
    graph = rdflib.Graph()
    with read_only_connection(store.root / "index.db") as connection:
        for row in connection.execute(ACCEPTED_TRIPLES_SQL):
            graph.add(codec.triple(row))
    graph += kernel.tbox
    return graph


def violations_of(store: Store, kernel: Kernel) -> list[str]:
    conforms, report = full_validation(accepted_view(store, kernel), kernel.shapes, inplace=True)
    if conforms:
        return []
    return sorted(str(message) for message in report.objects(None, rdflib.SH.resultMessage))


def user_unit(kernel: Kernel, store: Store, words: str, repository: Path, responds_to: str | None = None) -> str:
    result = api.propose_text(kernel, store, words, "user", repository, SESSION, responds_to=responds_to)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return result.records[0]


def model_unit(kernel: Kernel, store: Store, words: str, repository: Path) -> str:
    result = api.propose_text(kernel, store, words, "model", repository, SESSION)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return result.records[0]


def annotation_turtle(unit: str, record: str, confidence: str = "", prompt_version: str | None = "fixture") -> str:
    call = "" if prompt_version is None else f' ; om:promptVersion "{prompt_version}"'
    return f"""
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix obo: <http://purl.obolibrary.org/obo/> .
<{record}> a om:DiscourseAnnotation ;
    om:annotates <{unit}> ;
    om:dialogueAct [ a om:Inform ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;{confidence}
    om:contentAddress "sha256:{"0" * 64}" ;
    om:ingestionTime "{local_now()}"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "fixture"{call} ] .
"""


def annotation(kernel: Kernel, store: Store, unit: str) -> str:
    record = f"urn:uuid:{uuid.uuid4()}"
    result = api.propose_turtle(kernel, store, annotation_turtle(unit, record))
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return record


def confirmation(kernel: Kernel, store: Store, repository: Path, question: str) -> str:
    proposal = model_unit(kernel, store, question, repository)
    return user_unit(kernel, store, "yes", repository, responds_to=proposal)


def erase_annotated_user_unit(kernel: Kernel, store: Store, repository: Path) -> str:
    unit = user_unit(kernel, store, "my key is sk-test-0000", repository)
    annotation(kernel, store, unit)
    act = confirmation(kernel, store, repository, "Erase the unit that holds the key?")
    kernel.erase(store, [unit], ErasureReason.CONFIDENTIALITY, act, USER)
    return "E1 erase an annotated user unit"


def erase_confirmed_model_unit(kernel: Kernel, store: Store, repository: Path) -> str:
    user_unit(kernel, store, "my key is sk-test-0000", repository)
    proposal = model_unit(kernel, store, "Erase the unit that holds the key?", repository)
    act = user_unit(kernel, store, "yes", repository, responds_to=proposal)
    kernel.erase(store, [proposal], ErasureReason.CONFIDENTIALITY, act, USER)
    return "E2 erase the model unit a confirmation act responds to"


def retract_annotation(kernel: Kernel, store: Store, repository: Path) -> str:
    unit = user_unit(kernel, store, "the deadline is Friday", repository)
    reading = annotation(kernel, store, unit)
    act = confirmation(kernel, store, repository, "Retract that reading?")
    kernel.retract(store, [reading], act, USER)
    return "R1 retract an annotation"


def plain_dialogue(kernel: Kernel, store: Store, repository: Path) -> str:
    unit = user_unit(kernel, store, "the deadline is Friday", repository)
    annotation(kernel, store, unit)
    return "control: no state change"


@pytest.mark.parametrize(
    "sequence", [plain_dialogue, erase_annotated_user_unit, erase_confirmed_model_unit, retract_annotation]
)
def test_should_keep_the_accepted_view_conforming_after_an_allowed_operation_sequence(
    tmp_path: Path, repository: Path, patient_kernel: Kernel, sequence: Sequence
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        name = sequence(patient_kernel, store, repository)
        assert violations_of(store, patient_kernel) == [], name
        later = api.propose_text(patient_kernel, store, "next question", "user", repository, SESSION)
        assert later.verdict is Verdict.ACCEPTED, (name, later.to_json())
        annotation(patient_kernel, store, later.records[0])
        assert violations_of(store, patient_kernel) == [], name


def ntriples_body(turtle: str) -> bytes:
    return rdflib.Graph().parse(data=turtle, format="turtle").serialize(format="nt").encode("utf-8")


def planted_corruption(store: Store, turtle: str, record: str) -> None:
    triples = parse_ntriples(canonical_graph_body(record, ntriples_body(turtle)))
    with sqlite3.connect(store.root / "index.db") as connection:
        connection.executemany(
            "INSERT INTO triples (record_iri, s, p, o) VALUES (?, ?, ?, ?)", [(record, *triple) for triple in triples]
        )
        connection.execute(
            "INSERT INTO record_states (record_iri, kind, state, accepted_at) VALUES (?, ?, ?, ?)",
            (record, str(EventKind.ANNOTATION), str(RecordState.ACCEPTED), local_now()),
        )


def test_should_let_only_the_kernel_change_the_accepted_view(
    tmp_path: Path, repository: Path, patient_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        unit = user_unit(patient_kernel, store, "the deadline is Friday", repository)
        record = f"urn:uuid:{uuid.uuid4()}"
        unchecked = annotation_turtle(unit, record).replace("om:dimension om:taskDimension ;\n", "")
        assert not hasattr(store, "record_check"), "the store exposes an acceptance writer outside the kernel"
        store._append(EventKind.ANNOTATION, record, ntriples_body(unchecked))
        assert store.state(record).state is RecordState.PENDING
        assert (URIRef(record), RDF.type, OM.DiscourseAnnotation) not in accepted_view(store, patient_kernel)


def dangling_annotation(unit: str, record: str) -> str:
    return annotation_turtle("urn:uuid:00000000-0000-4000-8000-000000000000", record)


def confidence_without_prompt_version(unit: str, record: str) -> str:
    return annotation_turtle(unit, record, confidence=" obo:SEPIO_0000168 0.8 ;", prompt_version=None)


@pytest.mark.parametrize(
    "corruption",
    [dangling_annotation, confidence_without_prompt_version],
    ids=["dangling-annotates", "confidence-without-prompt-version"],
)
def test_should_find_corruption_already_stored_in_the_accepted_view(
    tmp_path: Path, repository: Path, patient_kernel: Kernel, corruption: Callable[[str, str], str]
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        unit = user_unit(patient_kernel, store, "the deadline is Friday", repository)
        record = f"urn:uuid:{uuid.uuid4()}"
        planted_corruption(store, corruption(unit, record), record)
        found = api.validate(patient_kernel, store)
        assert found.conforms is False
        assert record in {violation.focus for violation in found.violations}, [
            violation.detail for violation in found.violations
        ]


def test_should_report_a_clean_accepted_view_as_conforming(
    tmp_path: Path, repository: Path, patient_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", patient_kernel) as store:
        unit = user_unit(patient_kernel, store, "the deadline is Friday", repository)
        annotation(patient_kernel, store, unit)
        found = api.validate(patient_kernel, store)
        assert found.conforms is True
        assert found.violations == []
