import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import RDF, BNode, Literal, URIRef

from tests.kernel.support import OM, turtle_graph
from tests.store.support import ONTOLOGY_SHA256, USER_IRI, confirm, opaque_iri, open_store, record_check
from vartari.kernel.out_of_graph import (
    FILL_IN,
    KERNEL_GENERATED,
    QUOTE,
    RECORD_IDENTITY,
    fill_in_values,
    kernel_generated_violations,
    quote_texts,
    quote_violations,
    record_identity_violations,
)
from vartari.kernel.tbox import TboxFacts, load_tbox_facts
from vartari.ontology import ONTOLOGY_DIR
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.store import Store

UNIT_IRI = opaque_iri("oog-unit")
ANNOTATION_IRI = opaque_iri("oog-annotation")
UNIT_TEXT = "Alex moved to Lisbon in 2020, said the user, café included."


@pytest.fixture(scope="module")
def facts() -> TboxFacts:
    return load_tbox_facts(ONTOLOGY_DIR / "memory.ttl")


@pytest.fixture
def unit_store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "store") as store:
        store._append(EventKind.LAYER1_UNIT, UNIT_IRI, UNIT_TEXT.encode("utf-8"))
        record_check(store, opaque_iri("oog-unit-check"), UNIT_IRI, Verdict.ACCEPTED, ONTOLOGY_SHA256)
        yield store


def fragment_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def annotation(
    start: int, end: int, digest: str | None = None, unit: str = UNIT_IRI, role: URIRef = OM.contentQuote
) -> rdflib.Graph:
    graph = rdflib.Graph()
    quote = BNode()
    graph.add((URIRef(ANNOTATION_IRI), OM.hasQuote, quote))
    graph.add((quote, RDF.type, OM.Quote))
    graph.add((quote, OM.ofUnit, URIRef(unit)))
    graph.add((quote, OM.quoteRole, role))
    graph.add((quote, OM.startOffset, Literal(start)))
    graph.add((quote, OM.endOffset, Literal(end)))
    graph.add((quote, OM.fragmentHash, Literal(digest or fragment_hash(UNIT_TEXT[start:end]))))
    return graph


def test_should_accept_a_quote_when_its_offsets_and_hash_match_the_unit_text(unit_store: Store) -> None:
    assert quote_violations(annotation(0, 28), unit_store) == []


def test_should_count_offsets_in_code_points_when_the_unit_holds_non_ascii_text(unit_store: Store) -> None:
    start = UNIT_TEXT.index("café")
    assert quote_violations(annotation(start, start + 4), unit_store) == []
    assert len(UNIT_TEXT.encode("utf-8")) > len(UNIT_TEXT)
    assert [violation.check for violation in quote_violations(annotation(0, len(UNIT_TEXT) + 1), unit_store)] == [QUOTE]


def test_should_reject_an_annotation_when_its_quote_names_an_unknown_unit(unit_store: Store) -> None:
    violations = quote_violations(annotation(0, 5, unit=opaque_iri("oog-missing")), unit_store)
    assert [violation.check for violation in violations] == [QUOTE]
    assert "not a layer-1 unit on the chain" in violations[0].detail


def test_should_reject_an_annotation_when_its_fragment_hash_does_not_match_the_unit_text(unit_store: Store) -> None:
    violations = quote_violations(annotation(0, 5, digest=fragment_hash("other")), unit_store)
    assert [violation.check for violation in violations] == [QUOTE]
    assert "fragment hash" in violations[0].detail


@pytest.mark.parametrize(("start", "end"), [(-1, 4), (5, 5), (8, 3), (0, len(UNIT_TEXT) + 1)])
def test_should_reject_an_annotation_when_its_quote_offsets_exceed_the_unit(
    unit_store: Store, start: int, end: int
) -> None:
    violations = quote_violations(annotation(start, end, digest=fragment_hash("x")), unit_store)
    assert [violation.check for violation in violations] == [QUOTE]
    assert "offsets" in violations[0].detail


def test_should_reject_an_annotation_when_its_quote_names_an_erased_unit(unit_store: Store) -> None:
    act = confirm(unit_store)
    unit_store._erase([UNIT_IRI], ErasureReason.PRIVACY, act, USER_IRI)
    violations = quote_violations(annotation(0, 5), unit_store)
    assert [violation.check for violation in violations] == [QUOTE]


def test_should_read_the_quoted_text_of_each_content_quote(unit_store: Store) -> None:
    graph = annotation(0, 28)
    graph += annotation(30, 39, role=OM.referenceContext)
    assert quote_texts(graph, unit_store, OM.contentQuote) == [UNIT_TEXT[0:28]]


def test_should_mark_a_suspected_fill_in_when_a_retry_adds_a_value_absent_from_its_content_quotes() -> None:
    previous = turtle_graph('<urn:x:annotation> om:modelName "Lisbon" .')
    candidate = turtle_graph('<urn:x:annotation> om:modelName "Lisbon" , "Porto" .')
    assert fill_in_values(candidate, previous, ["Alex moved to Lisbon"]) == ["Porto"]


def test_should_accept_a_retry_when_its_new_value_appears_in_a_content_quote() -> None:
    previous = turtle_graph('<urn:x:annotation> om:modelName "Lisbon" .')
    candidate = turtle_graph('<urn:x:annotation> om:modelName "2020" .')
    assert fill_in_values(candidate, previous, ["Alex moved to Lisbon in 2020"]) == []


def test_should_not_count_a_reference_context_quote_when_a_retry_adds_a_value(unit_store: Store) -> None:
    graph = annotation(0, 28, role=OM.referenceContext)
    graph.add((URIRef(ANNOTATION_IRI), OM.modelName, Literal("Lisbon")))
    texts = quote_texts(graph, unit_store, OM.contentQuote)
    assert fill_in_values(graph, rdflib.Graph(), texts) == ["Lisbon"]


def test_should_match_after_nfc_only_when_the_fill_in_rule_compares_values() -> None:
    decomposed = "café"
    candidate = turtle_graph('<urn:x:annotation> om:modelName "café" , "CAFÉ" .')
    assert fill_in_values(candidate, rdflib.Graph(), [f"one {decomposed} please"]) == ["CAFÉ"]


def test_should_ignore_quote_coordinates_and_record_bookkeeping_when_values_are_compared() -> None:
    candidate = annotation(0, 4)
    candidate += turtle_graph(
        f'<{ANNOTATION_IRI}> om:contentAddress "sha256:{"a" * 64}" ; '
        'om:ingestionTime "2026-10-24T09:00:00+09:00"^^xsd:dateTime ; om:retryCount 1 .'
    )
    assert fill_in_values(candidate, rdflib.Graph(), []) == []


def test_should_reject_a_candidate_that_types_a_node_as_a_state_transition(facts: TboxFacts) -> None:
    for kernel_class in (OM.Retraction, OM.Erasure, OM.CheckResult, OM.RetryRecord, OM.StateTransition):
        graph = rdflib.Graph()
        graph.add((URIRef(ANNOTATION_IRI), RDF.type, kernel_class))
        assert [violation.check for violation in kernel_generated_violations(graph, facts)] == [KERNEL_GENERATED]
    graph = rdflib.Graph()
    graph.add((URIRef(ANNOTATION_IRI), RDF.type, OM.AssertionExtraction))
    assert kernel_generated_violations(graph, facts) == []


def test_should_reject_a_candidate_whose_record_node_differs_from_the_minted_iri(facts: TboxFacts) -> None:
    graph = rdflib.Graph()
    graph.add((URIRef(ANNOTATION_IRI), RDF.type, OM.AssertionExtraction))
    assert record_identity_violations(graph, facts, ANNOTATION_IRI) == []
    assert [violation.check for violation in record_identity_violations(graph, facts, opaque_iri("other"))] == [
        RECORD_IDENTITY
    ]
    graph.add((URIRef(opaque_iri("second")), RDF.type, OM.RelationshipSituation))
    assert [violation.check for violation in record_identity_violations(graph, facts, ANNOTATION_IRI)] == [
        RECORD_IDENTITY
    ]
    assert FILL_IN == "fill-in"
