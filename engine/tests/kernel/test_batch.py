import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import BNode, URIRef
from rdflib.compare import isomorphic

from tests.kernel.support import (
    ExampleSplit,
    nt_bytes,
    open_kernel_store,
    split_example,
)
from tests.kernel.test_gate import EXAMPLE_ORDER, FakeClock, SlowDl, extraction_graph, seed_units, unit_candidate
from tests.kernel.test_oracles import ASSERTION_CLUSTER, PROPOSAL_ORDER
from vartari.kernel.batch import (
    BatchShapeError,
    UnrelatedCandidateError,
    split_records,
)
from vartari.kernel.gate import Candidate, Kernel
from vartari.kernel.write_profile import PROFILE_EQUALITY, PROFILE_FUNCTIONAL
from vartari.store.chain import EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

PREFIXES = (
    "@prefix om: <https://w3id.org/vartari/ontology#> .\n"
    "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
    "@prefix ex: <https://w3id.org/vartari/example#> .\n"
)


class InjectedCrashError(RuntimeError):
    pass


@pytest.fixture(scope="module")
def split(stub_kernels: dict[str, Kernel]) -> ExampleSplit:
    return split_example(stub_kernels["khop1"].tbox, EXAMPLE_ORDER)


@pytest.fixture
def stub_kernel(stub_kernels: dict[str, Kernel]) -> Kernel:
    return stub_kernels["khop1"]


@pytest.fixture
def context_store(tmp_path: Path, stub_kernel: Kernel, split: ExampleSplit) -> Iterator[Store]:
    with open_kernel_store(tmp_path / "store", stub_kernel) as store:
        seed_units(store, split)
        yield store


def annotation(kernel: Kernel, split: ExampleSplit, extra: str = "") -> Candidate:
    record_iri = kernel.mint()
    return Candidate(EventKind.ANNOTATION, nt_bytes(extraction_graph(split, record_iri, extra)), record_iri=record_iri)


def assertion(record_iri: str, extra: str = "") -> Candidate:
    body = rdflib.Graph().parse(data=f"{PREFIXES}<{record_iri}> a om:Assertion .\n{extra}", format="turtle")
    return Candidate(EventKind.ONTOLOGY_ASSERTION, nt_bytes(body), record_iri=record_iri)


def batch_iris(candidates: list[Candidate]) -> set[str]:
    return {str(candidate.record_iri) for candidate in candidates}


def test_should_accept_related_annotations_together_when_proposed_as_one_batch(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    before = len(context_store.entries())
    candidates = [annotation(stub_kernel, split), annotation(stub_kernel, split)]
    outcome = stub_kernel.propose_batch(context_store, candidates)
    assert outcome.verdict is Verdict.ACCEPTED and not outcome.retry
    assert [item.verdict for item in outcome.outcomes] == [Verdict.ACCEPTED, Verdict.ACCEPTED]
    assert [item.record_iri for item in outcome.outcomes] == [candidate.record_iri for candidate in candidates]
    assert {context_store.state(iri).state for iri in batch_iris(candidates)} == {RecordState.ACCEPTED}
    assert len(context_store.entries()) == before + 4
    assert context_store.verify().ok


def test_should_reject_the_whole_batch_and_name_the_candidate_when_one_candidate_is_rejected(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    clean = annotation(stub_kernel, split)
    forged = annotation(stub_kernel, split)
    forged = Candidate(
        forged.kind,
        forged.body + f"<{forged.record_iri}> <http://www.w3.org/2002/07/owl#sameAs> <urn:x:other> .\n".encode(),
        record_iri=forged.record_iri,
    )
    outcome = stub_kernel.propose_batch(context_store, [clean, forged])
    assert outcome.verdict is Verdict.REJECTED
    assert outcome.rejected == (forged.record_iri,)
    assert outcome.outcomes[0].violations == ()
    assert PROFILE_EQUALITY in {violation.check for violation in outcome.outcomes[1].violations}
    assert [item.verdict for item in outcome.outcomes] == [Verdict.REJECTED, Verdict.REJECTED]
    states = context_store.states()
    assert {states[iri].state for iri in batch_iris([clean, forged])} == {RecordState.REJECTED}
    assert context_store.match(f"<{clean.record_iri}>", None, None, frozenset({RecordState.ACCEPTED})) == []


def test_should_write_none_of_the_batch_when_a_crash_hits_between_two_record_entries(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = context_store.entries()
    candidates = [annotation(stub_kernel, split), annotation(stub_kernel, split)]
    original = context_store._ledger._insert_entry
    calls = []

    def crash_on_second(connection: object, draft: object) -> object:
        calls.append(draft)
        if len(calls) == 2:
            raise InjectedCrashError
        return original(connection, draft)

    monkeypatch.setattr(context_store._ledger, "_insert_entry", crash_on_second)
    with pytest.raises(InjectedCrashError):
        stub_kernel.propose_batch(context_store, candidates)
    monkeypatch.setattr(context_store._ledger, "_insert_entry", original)
    assert context_store.entries() == before
    assert all(context_store.record_entry(iri) is None for iri in batch_iris(candidates))
    assert context_store.verify().ok
    retried = stub_kernel.propose_batch(context_store, candidates)
    assert retried.verdict is Verdict.ACCEPTED


def test_should_refuse_an_unrelated_candidate_in_a_batch(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    before = len(context_store.entries())
    unrelated = assertion(stub_kernel.mint())
    with pytest.raises(UnrelatedCandidateError, match=str(unrelated.record_iri)):
        stub_kernel.propose_batch(context_store, [annotation(stub_kernel, split), unrelated])
    assert len(context_store.entries()) == before


def test_should_reject_a_functional_conflict_that_only_the_union_of_the_batch_shows(
    stub_kernel: Kernel, tmp_path: Path
) -> None:
    first = assertion(stub_kernel.mint(), "<urn:x:s> om:agentKind <urn:x:v1> .")
    second = assertion(stub_kernel.mint(), "<urn:x:s> om:agentKind <urn:x:v2> .")
    with open_kernel_store(tmp_path / "alone", stub_kernel) as store:
        alone = [stub_kernel.propose(store, candidate) for candidate in (first, second)]
    assert all(PROFILE_FUNCTIONAL not in {v.check for v in outcome.violations} for outcome in alone)
    with open_kernel_store(tmp_path / "batch", stub_kernel) as store:
        outcome = stub_kernel.propose_batch(store, [first, second])
    assert outcome.verdict is Verdict.REJECTED
    assert set(outcome.rejected) == batch_iris([first, second])
    assert all(PROFILE_FUNCTIONAL in {v.check for v in item.violations} for item in outcome.outcomes)


def test_should_time_out_the_whole_batch_and_tell_the_writer_to_retry_when_it_passes_the_limit(
    tmp_path: Path, split: ExampleSplit
) -> None:
    clock = FakeClock()
    kernel = Kernel.open(dl=SlowDl(clock, 3.0), clock=clock)
    try:
        with open_kernel_store(tmp_path / "store", kernel) as store:
            seed_units(store, split)
            candidates = [annotation(kernel, split), annotation(kernel, split)]
            outcome = kernel.propose_batch(store, candidates)
            assert outcome.verdict is Verdict.TIMEOUT and outcome.retry
            assert [item.verdict for item in outcome.outcomes] == [Verdict.TIMEOUT, Verdict.TIMEOUT]
            assert {store.state(iri).state for iri in batch_iris(candidates)} == {RecordState.PENDING}
    finally:
        kernel.close()


def test_should_propose_one_candidate_as_a_batch_of_one_without_the_sharing_rule(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    single = stub_kernel.propose_batch(context_store, [unit_candidate(split, stub_kernel.mint())])
    assert single.verdict is Verdict.ACCEPTED and len(single.outcomes) == 1
    lone = stub_kernel.propose(context_store, assertion(stub_kernel.mint()))
    assert lone.check_entry.record_iri != lone.record_iri


def test_should_refuse_an_empty_batch(stub_kernel: Kernel, context_store: Store) -> None:
    with pytest.raises(ValueError):
        stub_kernel.propose_batch(context_store, [])


def fresh_blanks(graph: rdflib.Graph) -> rdflib.Graph:
    renamed: dict[BNode, BNode] = {}
    copy = rdflib.Graph()
    for triple in graph:
        copy.add(tuple(renamed.setdefault(term, BNode()) if isinstance(term, BNode) else term for term in triple))
    return copy


def turtle_of(graphs: list[rdflib.Graph]) -> str:
    union = rdflib.Graph()
    for graph in graphs:
        union += graph
    return union.serialize(format="turtle")


def test_should_split_turtle_into_one_candidate_per_record_subject_with_its_blank_node_closure(
    stub_kernel: Kernel, split: ExampleSplit
) -> None:
    first, second = (fresh_blanks(extraction_graph(split, stub_kernel.mint())) for _ in range(2))
    candidates = split_records(turtle_of([first, second]), stub_kernel.facts)
    by_iri = {candidate.record_iri: candidate for candidate in candidates}
    assert len(candidates) == 2
    for graph in (first, second):
        record_iri = next(str(node) for node in graph.subjects() if isinstance(node, URIRef))
        candidate = by_iri[record_iri]
        assert candidate.kind is EventKind.ANNOTATION
        parsed = rdflib.Graph().parse(data=candidate.body.decode(), format="nt")
        assert isomorphic(parsed, graph)


def test_should_refuse_turtle_with_a_triple_that_belongs_to_no_record(stub_kernel: Kernel, split: ExampleSplit) -> None:
    extra = rdflib.Graph().parse(data=f"{PREFIXES}<urn:x:loose> om:agentKind <urn:x:v> .", format="turtle")
    with pytest.raises(BatchShapeError, match="urn:x:loose"):
        split_records(turtle_of([extraction_graph(split, stub_kernel.mint()), extra]), stub_kernel.facts)


def test_should_refuse_turtle_whose_record_subject_has_no_gated_kind(stub_kernel: Kernel) -> None:
    text = f"{PREFIXES}<urn:uuid:7d6f4b0c-1f43-5d8e-9a52-0b7f3e2c9d10> a om:DiscourseUnit ."
    with pytest.raises(BatchShapeError, match="DiscourseUnit"):
        split_records(text, stub_kernel.facts)


def test_should_refuse_turtle_where_two_records_share_a_blank_node(stub_kernel: Kernel) -> None:
    shared = BNode()
    graph = rdflib.Graph()
    for record_iri in (
        "urn:uuid:6c1d2e3f-4a5b-5c6d-8e7f-001122334455",
        "urn:uuid:7c1d2e3f-4a5b-5c6d-8e7f-001122334455",
    ):
        graph += rdflib.Graph().parse(data=f"{PREFIXES}<{record_iri}> a om:Assertion .", format="turtle")
        graph.add((URIRef(record_iri), URIRef("https://w3id.org/vartari/ontology#hasAssumption"), shared))
    with pytest.raises(BatchShapeError, match="blank node"):
        split_records(graph.serialize(format="turtle"), stub_kernel.facts)


def test_should_refuse_turtle_that_does_not_parse(stub_kernel: Kernel) -> None:
    with pytest.raises(BatchShapeError):
        split_records("this is not turtle <", stub_kernel.facts)


def test_should_split_the_example_assertion_cluster_back_into_its_seven_records(stub_kernel: Kernel) -> None:
    records = split_example(stub_kernel.tbox, PROPOSAL_ORDER).records
    cluster = [record for record in records if record.name in ASSERTION_CLUSTER]
    candidates = split_records(turtle_of([record.graph for record in cluster]), stub_kernel.facts)
    assert {(candidate.record_iri, candidate.kind) for candidate in candidates} == {
        (record.iri, record.kind) for record in cluster
    }
    by_iri = {candidate.record_iri: candidate for candidate in candidates}
    for record in cluster:
        assert isomorphic(rdflib.Graph().parse(data=by_iri[record.iri].body.decode(), format="nt"), record.graph)


PARTICIPANT_PREFIXES = f"{PREFIXES}@prefix schema: <https://schema.org/> .\n"
SITUATION = "urn:uuid:1e2f3a4b-5c6d-4e7f-8a9b-0c1d2e3f4a5b"
OTHER_SITUATION = "urn:uuid:2e2f3a4b-5c6d-4e7f-8a9b-0c1d2e3f4a5b"


def situation_naming(record_iri: str, participant: str) -> str:
    return f"<{record_iri}> a om:RelationshipSituation ; om:relationshipSubject <{participant}> .\n"


def test_should_carry_a_participant_type_in_the_record_that_names_the_participant(stub_kernel: Kernel) -> None:
    text = f"{PARTICIPANT_PREFIXES}{situation_naming(SITUATION, 'urn:x:task')}<urn:x:task> a schema:Action ."
    [record] = split_records(text, stub_kernel.facts)
    body = rdflib.Graph().parse(data=record.body.decode(), format="nt")
    assert record.record_iri == SITUATION
    assert (URIRef("urn:x:task"), rdflib.RDF.type, URIRef("https://schema.org/Action")) in body


def test_should_refuse_a_participant_triple_other_than_its_type(stub_kernel: Kernel) -> None:
    text = f'{PARTICIPANT_PREFIXES}{situation_naming(SITUATION, "urn:x:task")}<urn:x:task> schema:name "kernel" .'
    with pytest.raises(BatchShapeError, match="urn:x:task"):
        split_records(text, stub_kernel.facts)


def test_should_carry_a_participant_type_into_every_record_that_names_the_participant(stub_kernel: Kernel) -> None:
    text = (
        f"{PARTICIPANT_PREFIXES}{situation_naming(SITUATION, 'urn:x:task')}"
        f"{situation_naming(OTHER_SITUATION, 'urn:x:task')}<urn:x:task> a schema:Action ."
    )
    records = split_records(text, stub_kernel.facts)
    bodies = {record.record_iri: rdflib.Graph().parse(data=record.body.decode(), format="nt") for record in records}
    assert set(bodies) == {SITUATION, OTHER_SITUATION}
    for body in bodies.values():
        assert (URIRef("urn:x:task"), rdflib.RDF.type, URIRef("https://schema.org/Action")) in body


def test_should_name_the_participant_triple_other_than_its_type_when_several_records_name_the_participant(
    stub_kernel: Kernel,
) -> None:
    text = (
        f"{PARTICIPANT_PREFIXES}{situation_naming(SITUATION, 'urn:x:task')}"
        f"{situation_naming(OTHER_SITUATION, 'urn:x:task')}"
        '<urn:x:task> a schema:Action ; schema:name "kernel" .'
    )
    with pytest.raises(BatchShapeError) as refused:
        split_records(text, stub_kernel.facts)
    message = str(refused.value)
    assert '1 triples belong to no record: <urn:x:task> <https://schema.org/name> "kernel"' in message
    assert "a schema:Action" not in message
    assert "<https://schema.org/Action>" not in message


def test_should_refuse_turtle_with_a_malformed_iri(stub_kernel: Kernel) -> None:
    with pytest.raises(BatchShapeError, match="urn:x:bad iri"):
        split_records("<urn:x:bad iri> <urn:x:p> <urn:x:o> .", stub_kernel.facts)


FORBIDDEN_IN_IRIREF = {
    "pipe": "|",
    "caret": "^",
    "backtick": "`",
    "double-quote": '"',
    "less-than": "<",
    "backslash": "\\",
}
WELL_FORMED_ODD_IRI = "urn:x:ok~!$&'()*+,;=-._:@%7C/é"


@pytest.mark.parametrize("character", FORBIDDEN_IN_IRIREF.values(), ids=FORBIDDEN_IN_IRIREF.keys())
def test_should_refuse_turtle_with_an_iri_holding_a_character_iriref_forbids(
    character: str, stub_kernel: Kernel
) -> None:
    iri = f"urn:x:bad{character}iri"
    with pytest.raises(BatchShapeError, match=re.escape(f"not Turtle: malformed IRIs {[iri]!r}")):
        split_records(f"<{iri}> <urn:x:p> <urn:x:o> .", stub_kernel.facts)


def test_should_accept_a_well_formed_iri_holding_unusual_characters(stub_kernel: Kernel) -> None:
    [record] = split_records(
        f"{PARTICIPANT_PREFIXES}{situation_naming(SITUATION, WELL_FORMED_ODD_IRI)}", stub_kernel.facts
    )
    body = rdflib.Graph().parse(data=record.body.decode(), format="nt")
    assert URIRef(WELL_FORMED_ODD_IRI) in set(body.objects())


def test_should_list_malformed_iris_in_sorted_order(stub_kernel: Kernel) -> None:
    iris = [f"urn:x:bad iri {letter}" for letter in "lkjihgfedcba"]
    text = " ".join(f"<{iri}> <urn:x:p> <urn:x:o> ." for iri in iris)
    with pytest.raises(BatchShapeError, match=re.escape(f"malformed IRIs {sorted(iris)!r}")):
        split_records(text, stub_kernel.facts)
