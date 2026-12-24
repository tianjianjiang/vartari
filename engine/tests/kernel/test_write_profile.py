import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib

from tests.kernel.support import ExampleSplit, nt_bytes, open_kernel_store, seed_accepted, split_example, turtle_graph
from tests.kernel.test_gate import EXAMPLE_ORDER, extraction_graph, seed_units
from tests.kernel.test_oracles import ASSERTION_CLUSTER, PROPOSAL_ORDER, proposed_example
from tests.store.support import opaque_iri
from vartari.kernel.classifier import REASON_ORDER
from vartari.kernel.gate import Candidate, CheckOutcome, Kernel
from vartari.kernel.hermit_client import OUTCOME_CONSISTENT, OUTCOME_INCONSISTENT
from vartari.kernel.index_view import TermCodec, delta_graph
from vartari.kernel.write_profile import (
    PROFILE_CHECKS,
    PROFILE_CLASS_EXPRESSION,
    PROFILE_EQUALITY,
    PROFILE_FUNCTIONAL,
    PROFILE_SKOLEM,
)
from vartari.store.chain import EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store, canonical_graph_body

SKOLEM_PATTERN = re.compile(r"<([^>]*/\.well-known/genid/[^>]*)>")
UNWIRED_BENCH_RULES = ("same-as-triple", "transitive-edge", "transitive-restriction", "functional-conflict")
FORGED_PROBES = (
    ("forged_asym", "<urn:x:Y> om:previousVersion _:x .", "<{SK}> om:previousVersion <urn:x:Y> ."),
    ("forged_disjoint", "_:x a om:DiscourseUnit .", "<{SK}> a om:Assertion ."),
    ("forged_functional_dt", "_:q om:startOffset 3 .", "<{SK}> om:startOffset 5 ."),
)
CONTROL_PROBES = (
    ("control_asym_iri", "<urn:x:Z> om:previousVersion <urn:x:Y> .", "<urn:x:Y> om:previousVersion <urn:x:Z> ."),
    ("control_disjoint_iri", "<urn:x:Q> a om:DiscourseUnit .", "<urn:x:Q> a om:Assertion ."),
    (
        "fresh_bnode_obj_to_stored_iri_disjoint",
        "<urn:x:U> a om:DiscourseUnit .",
        "_:b om:embeddedIn <urn:x:U> . <urn:x:U> a om:Assertion .",
    ),
)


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


def propose_annotation(kernel: Kernel, store: Store, split: ExampleSplit, extra: str = "") -> CheckOutcome:
    record_iri = kernel.mint()
    body = nt_bytes(extraction_graph(split, record_iri, extra))
    return kernel.propose(store, Candidate(EventKind.ANNOTATION, body, record_iri=record_iri))


def checks(outcome: CheckOutcome) -> set[str]:
    return {violation.check for violation in outcome.violations}


def profile_checks(outcome: CheckOutcome) -> set[str]:
    return checks(outcome) & set(PROFILE_CHECKS)


def seeded_skolem(store: Store, name: str, stored: str) -> str:
    graph = turtle_graph(stored)
    record_iri = seed_accepted(store, name, graph)
    match = SKOLEM_PATTERN.search(canonical_graph_body(record_iri, nt_bytes(graph)).decode())
    return "" if match is None else match.group(1)


def assert_rejected_for(outcome: CheckOutcome, check: str) -> None:
    assert outcome.verdict is Verdict.REJECTED and outcome.state is RecordState.REJECTED
    assert check in checks(outcome)
    assert outcome.deferred_reasons == ()


def test_should_reject_an_annotation_that_types_a_node_with_a_class_expression(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    extra = "<urn:x:n> a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:allValuesFrom om:DiscourseUnit ] ."
    outcome = propose_annotation(stub_kernel, context_store, split, extra)
    assert_rejected_for(outcome, PROFILE_CLASS_EXPRESSION)
    assert profile_checks(outcome) == {PROFILE_CLASS_EXPRESSION}


@pytest.mark.parametrize(
    "extra",
    [
        "<urn:x:a> owl:sameAs <urn:x:b> .",
        "<urn:x:a> owl:differentFrom <urn:x:b> .",
        (
            "[] a owl:NegativePropertyAssertion ; owl:sourceIndividual <urn:x:a> ; "
            "owl:assertionProperty om:respondsTo ; owl:targetIndividual <urn:x:b> ."
        ),
        "[] a owl:AllDifferent ; owl:distinctMembers ( <urn:x:a> <urn:x:b> ) .",
    ],
    ids=["same-as", "different-from", "negative-property-assertion", "all-different"],
)
def test_should_reject_an_annotation_that_uses_an_equality_or_negative_assertion_term(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit, extra: str
) -> None:
    outcome = propose_annotation(stub_kernel, context_store, split, extra)
    assert_rejected_for(outcome, PROFILE_EQUALITY)
    assert profile_checks(outcome) == {PROFILE_EQUALITY}


def test_should_accept_an_agent_label_because_the_agent_shape_requires_it(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    outcome = propose_annotation(stub_kernel, context_store, split, '<urn:x:a> rdfs:label "a label" .')
    assert profile_checks(outcome) == set()


@pytest.mark.parametrize(
    "extra",
    [
        "<urn:x:q> om:startOffset 3 , 5 .",
        "<urn:x:a> om:respondsTo <urn:x:b> , <urn:x:c> .",
    ],
    ids=["data-property", "object-property"],
)
def test_should_reject_a_new_subject_with_two_values_of_one_functional_property(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit, extra: str
) -> None:
    outcome = propose_annotation(stub_kernel, context_store, split, extra)
    assert_rejected_for(outcome, PROFILE_FUNCTIONAL)
    assert profile_checks(outcome) == {PROFILE_FUNCTIONAL}


def test_should_reject_a_second_value_of_a_functional_property_on_an_accepted_subject(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    seed_accepted(context_store, "stored-offset", turtle_graph("<urn:x:q> om:startOffset 3 ."))
    outcome = propose_annotation(stub_kernel, context_store, split, "<urn:x:q> om:startOffset 5 .")
    assert_rejected_for(outcome, PROFILE_FUNCTIONAL)
    assert any(violation.focus == "urn:x:q" for violation in outcome.violations)


def test_should_not_count_a_repeated_value_or_a_pending_value_as_a_functional_conflict(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    seed_accepted(context_store, "same-offset", turtle_graph("<urn:x:q> om:startOffset 3 ."))
    context_store._append(
        EventKind.ONTOLOGY_ASSERTION,
        opaque_iri("pending-offset"),
        nt_bytes(turtle_graph("<urn:x:q> om:startOffset 9 .")),
    )
    outcome = propose_annotation(stub_kernel, context_store, split, "<urn:x:q> om:startOffset 3 .")
    assert PROFILE_FUNCTIONAL not in checks(outcome)


@pytest.mark.parametrize("probe", FORGED_PROBES, ids=lambda probe: probe[0])
def test_should_reject_a_skolem_iri_that_names_another_records_blank_node(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit, probe: tuple[str, str, str]
) -> None:
    name, stored, delta = probe
    skolem = seeded_skolem(context_store, name, stored)
    assert skolem
    outcome = propose_annotation(stub_kernel, context_store, split, delta.format(SK=skolem))
    assert_rejected_for(outcome, PROFILE_SKOLEM)
    assert any(violation.focus == skolem for violation in outcome.violations)


def test_should_reject_a_skolem_iri_whose_path_only_contains_the_genid_segment(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    extra = "<urn:x:elsewhere/.well-known/genid/n1> om:startOffset 1 ."
    outcome = propose_annotation(stub_kernel, context_store, split, extra)
    assert_rejected_for(outcome, PROFILE_SKOLEM)


def test_should_allow_a_skolem_iri_under_the_candidates_own_record_iri(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    record_iri = stub_kernel.mint()
    graph = extraction_graph(split, record_iri, f"<{record_iri}/.well-known/genid/own> om:startOffset 1 .")
    outcome = stub_kernel.propose(
        context_store, Candidate(EventKind.ANNOTATION, nt_bytes(graph), record_iri=record_iri)
    )
    assert profile_checks(outcome) == set()


@pytest.mark.parametrize("probe", CONTROL_PROBES, ids=lambda probe: probe[0])
def test_should_leave_the_probe_controls_to_the_check_scope(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit, probe: tuple[str, str, str]
) -> None:
    name, stored, delta = probe
    seed_accepted(context_store, name, turtle_graph(stored))
    outcome = propose_annotation(stub_kernel, context_store, split, delta)
    assert profile_checks(outcome) == set()


def test_should_reject_forged_asym_although_the_khop1_scope_alone_misses_it(
    scope_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    kernel = scope_kernels["khop1"]
    name, stored, delta_text = FORGED_PROBES[0]
    with open_kernel_store(tmp_path / "store", kernel) as store:
        stored_graph = turtle_graph(stored)
        stored_iri = seed_accepted(store, name, stored_graph)
        stored_body = canonical_graph_body(stored_iri, nt_bytes(stored_graph))
        match = SKOLEM_PATTERN.search(stored_body.decode())
        assert match is not None
        skolem = match.group(1)
        record_iri = kernel.mint()
        candidate_body = nt_bytes(turtle_graph(delta_text.format(SK=skolem)))
        codec = TermCodec()
        delta = delta_graph(canonical_graph_body(record_iri, candidate_body), codec)
        scoped = kernel.reason(kernel.extract(store, delta, (), codec).scope.dl_graph()).outcome
        whole = rdflib.Graph()
        whole.parse(data=stored_body.decode(), format="nt")
        whole.parse(data=canonical_graph_body(record_iri, candidate_body).decode(), format="nt")
        assert (scoped, kernel.reason(whole).outcome) == (OUTCOME_CONSISTENT, OUTCOME_INCONSISTENT)
        outcome = kernel.propose(store, Candidate(EventKind.ONTOLOGY_ASSERTION, candidate_body, record_iri=record_iri))
    assert outcome.verdict is Verdict.REJECTED
    assert PROFILE_SKOLEM in checks(outcome)


def test_should_leave_every_example_record_free_of_profile_violations_in_oracle_order(
    stub_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    outcomes = proposed_example(stub_kernels["khop1"], tmp_path / "store")
    assert set(outcomes) == set(PROPOSAL_ORDER)
    assert {name: profile_checks(outcome) for name, outcome in outcomes.items()} == {
        name: set() for name in PROPOSAL_ORDER
    }
    assert {name: outcome.verdict for name, outcome in outcomes.items() if name not in ASSERTION_CLUSTER} == {
        name: Verdict.ACCEPTED for name in PROPOSAL_ORDER if name not in ASSERTION_CLUSTER
    }


def test_should_not_wire_the_bench_pending_routing_rules_into_the_kernel() -> None:
    assert not set(UNWIRED_BENCH_RULES) & (set(REASON_ORDER) | set(PROFILE_CHECKS))
    kernel_dir = Path(__file__).resolve().parents[2] / "src" / "vartari" / "kernel"
    sources = "".join(path.read_text(encoding="utf-8") for path in sorted(kernel_dir.glob("*.py")))
    assert "pending_share" not in sources
    assert not [rule for rule in UNWIRED_BENCH_RULES if f'"{rule}"' in sources]
