import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import rdflib
from rdflib import URIRef

from tests.kernel.injections import Injection, injections
from tests.kernel.support import (
    EXAMPLE_PATH,
    INVALID_PATH,
    DlControl,
    ExampleRecord,
    ExampleSplit,
    append_pending,
    dl_controls,
    nt_bytes,
    open_kernel_store,
    seed_accepted,
    split_example,
)
from vartari.kernel.classifier import PUNNING_BY_DELTA, SCHEMA_CHANGE, classify_delta
from vartari.kernel.gate import SCOPE_NAMES, Candidate, CheckOutcome, Kernel
from vartari.kernel.hermit_client import OUTCOME_CONSISTENT, OUTCOME_INCONSISTENT
from vartari.kernel.index_view import TermCodec, delta_graph
from vartari.ontology import ONTOLOGY_DIR
from vartari.store.chain import EventKind, Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

PROPOSAL_ORDER = (
    "unit_model_output",
    "unit_lives",
    "unit_paste_turn",
    "unit_paste",
    "unit_search",
    "unit_confirm",
    "unit_march",
    "unit_revoke",
    "unit_confirm_cleanup",
    "extraction_lives",
    "situation_lives",
    "extraction_march",
    "situation_march",
    "link_search",
    "annotation_revoke",
    "retraction_interpretation",
    "suspicion_level3",
    "suspected_embedding",
    "revocation_confirm",
)
ASSERTION_CLUSTER = (
    "extraction_lives",
    "situation_lives",
    "extraction_march",
    "situation_march",
    "link_search",
    "retraction_interpretation",
    "suspicion_level3",
)
CONTROLS = dl_controls()
INJECTIONS = injections()


def shacl_gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("shacl_gate", ONTOLOGY_DIR / "shacl_gate.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stored_delta(store: Store, record_iri: str, codec: TermCodec) -> rdflib.Graph:
    entry = store.record_entry(record_iri)
    assert entry is not None and entry.content_sha256 is not None
    return delta_graph(store.content(entry.content_sha256) or b"", codec)


def scope_check(kernel: Kernel, store: Store, name: str, graph: rdflib.Graph) -> tuple[rdflib.Graph, object]:
    pending = append_pending(store, name, graph)
    codec = TermCodec()
    delta = stored_delta(store, pending, codec)
    return delta, kernel.extract(store, delta, (pending,), codec)


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_conform_and_stay_consistent_when_the_example_is_checked_through_the_kernel(
    scope_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = scope_kernels[scope]
    example = rdflib.Graph().parse(EXAMPLE_PATH, format="turtle")
    with open_kernel_store(tmp_path / "store", kernel) as store:
        _, extracted = scope_check(kernel, store, "example", example)
        shacl = kernel.validate_shapes(extracted)
        assert shacl.conforms and not shacl.timed_out
        assert kernel.reason(extracted.scope.dl_graph()).outcome == OUTCOME_CONSISTENT


def test_should_defer_the_whole_example_as_one_delta_because_it_carries_schema_triples(
    scope_kernels: dict[str, Kernel],
) -> None:
    kernel = scope_kernels["khop1"]
    example = rdflib.Graph().parse(EXAMPLE_PATH, format="turtle")
    reasons = classify_delta(example, kernel.facts, example + kernel.tbox)
    assert SCHEMA_CHANGE in reasons and PUNNING_BY_DELTA not in reasons


def example_candidate(split: ExampleSplit, record: ExampleRecord) -> Candidate:
    if record.kind is EventKind.LAYER1_UNIT:
        return Candidate(
            record.kind, split.texts[record.iri].encode(), record_iri=record.iri, description=nt_bytes(record.graph)
        )
    return Candidate(record.kind, nt_bytes(record.graph), record_iri=record.iri)


def proposed_example(kernel: Kernel, root: Path) -> dict[str, CheckOutcome]:
    split = split_example(kernel.tbox, PROPOSAL_ORDER)
    assert {record.name for record in split.records} == set(PROPOSAL_ORDER)
    outcomes = {}
    with open_kernel_store(root, kernel) as store:
        seed_accepted(store, "context", split.context)
        for record in split.records:
            outcomes[record.name] = kernel.propose(store, example_candidate(split, record))
        assert store.verify().ok
    return outcomes


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_accept_every_example_record_that_needs_no_assertion_when_proposed_in_dependency_order(
    scope_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = scope_kernels[scope]
    outcomes = proposed_example(kernel, tmp_path / "store")
    accepted = {
        name: (outcome.verdict, outcome.violations, outcome.deferred_reasons)
        for name, outcome in outcomes.items()
        if name not in ASSERTION_CLUSTER
    }
    assert accepted == {name: (Verdict.ACCEPTED, (), ()) for name in accepted}
    assert {outcome.check_entry.ontology_sha256 for outcome in outcomes.values()} == {kernel.ontology_sha256}


def test_should_accept_the_annotation_and_assertion_records_of_the_example_when_proposed_as_one_batch(
    scope_kernels: dict[str, Kernel], tmp_path: Path
) -> None:
    kernel = scope_kernels["khop1"]
    split = split_example(kernel.tbox, PROPOSAL_ORDER)
    with open_kernel_store(tmp_path / "store", kernel) as store:
        seed_accepted(store, "context", split.context)
        singles = [
            kernel.propose(store, example_candidate(split, record))
            for record in split.records
            if record.name not in ASSERTION_CLUSTER
        ]
        cluster = [example_candidate(split, record) for record in split.records if record.name in ASSERTION_CLUSTER]
        outcome = kernel.propose_batch(store, cluster)
        assert store.verify().ok
        states = store.states()
    assert {single.verdict for single in singles} == {Verdict.ACCEPTED}
    assert len(cluster) == len(ASSERTION_CLUSTER)
    assert (outcome.verdict, outcome.rejected) == (Verdict.ACCEPTED, ())
    assert [(item.verdict, item.violations) for item in outcome.outcomes] == [(Verdict.ACCEPTED, ())] * len(cluster)
    assert {states[str(candidate.record_iri)].state for candidate in cluster} == {RecordState.ACCEPTED}


def test_should_list_a_map_line_for_every_declared_bad_node() -> None:
    gate = shacl_gate()
    bad = gate.declared_bad_nodes()
    expected = gate.expected_map()
    assert bad and sorted(expected) == bad


@pytest.mark.parametrize("scope", SCOPE_NAMES)
def test_should_flag_every_bad_node_for_its_listed_reason_when_the_invalid_fixture_is_one_delta(
    scope_kernels: dict[str, Kernel], tmp_path: Path, scope: str
) -> None:
    kernel = scope_kernels[scope]
    gate = shacl_gate()
    with open_kernel_store(tmp_path / "store", kernel) as store:
        seed_accepted(store, "example", rdflib.Graph().parse(EXAMPLE_PATH, format="turtle"))
        _, extracted = scope_check(kernel, store, "invalid", rdflib.Graph().parse(INVALID_PATH, format="turtle"))
        result = kernel.validate_shapes(extracted)
    assert not result.conforms
    results = gate.signatures(result.report, kernel.shapes, extracted.scope.graph)
    by_local = {gate.local(focus): found for focus, found in results.items() if isinstance(focus, URIRef)}
    failures = []
    for node, (shape, fragments) in gate.expected_map().items():
        found = by_local.get(node, [])
        missing = [fragment for fragment in fragments if not any(s == shape and fragment in d for s, d in found)]
        if not found or missing:
            failures.append((node, shape, missing, found))
    flagged_examples = sorted(gate.local(node) for node in gate.example_subjects() if node in results)
    assert failures == []
    assert flagged_examples == []


@pytest.mark.parametrize("control", CONTROLS, ids=lambda control: Path(control.name).stem)
def test_should_match_the_listed_outcome_when_a_dl_control_runs_as_a_level_one_check(
    hermit_kernel: Kernel, control: DlControl
) -> None:
    graph = rdflib.Graph().parse(data=control.turtle, format="turtle")
    assert hermit_kernel.reason(graph).outcome == control.outcome


@pytest.mark.parametrize("scope", SCOPE_NAMES)
@pytest.mark.parametrize("control", CONTROLS, ids=lambda control: Path(control.name).stem)
def test_should_match_the_listed_outcome_when_a_dl_control_runs_on_each_check_scope(
    scope_kernels: dict[str, Kernel], tmp_path: Path, control: DlControl, scope: str
) -> None:
    kernel = scope_kernels[scope]
    with open_kernel_store(tmp_path / "store", kernel) as store:
        _, extracted = scope_check(kernel, store, "control", rdflib.Graph().parse(data=control.turtle, format="turtle"))
        assert extracted.reasons == ()
        assert kernel.reason(extracted.scope.dl_graph()).outcome == control.outcome


def detection(kernel: Kernel, root: Path, case: Injection) -> str:
    with open_kernel_store(root, kernel) as store:
        seed_accepted(store, f"{case.name}-chain", case.store)
        delta, extracted = scope_check(kernel, store, f"{case.name}-delta", case.delta)
        assert classify_delta(delta, kernel.facts) == ()
        assert extracted.reasons == ()
        return kernel.reason(extracted.scope.dl_graph()).outcome


@pytest.mark.parametrize("case", INJECTIONS, ids=[case.name for case in INJECTIONS])
def test_should_detect_each_injected_contradiction_through_the_store_path_with_the_closure_index(
    scope_kernels: dict[str, Kernel], tmp_path: Path, case: Injection
) -> None:
    expected = OUTCOME_INCONSISTENT if case.inconsistent else OUTCOME_CONSISTENT
    assert detection(scope_kernels["closure_index"], tmp_path / "store", case) == expected


@pytest.mark.parametrize("scope", ["khop1", "read_path"])
@pytest.mark.parametrize(
    "case", [case for case in INJECTIONS if case.hops == 1 or not case.inconsistent], ids=lambda case: case.name
)
def test_should_detect_the_one_hop_injections_and_pass_the_controls_on_the_other_scopes(
    scope_kernels: dict[str, Kernel], tmp_path: Path, case: Injection, scope: str
) -> None:
    outcome = detection(scope_kernels[scope], tmp_path / "store", case)
    if not case.inconsistent:
        assert outcome == OUTCOME_CONSISTENT
    elif scope == "khop1":
        assert outcome == OUTCOME_INCONSISTENT


@pytest.mark.parametrize("hops", [1, 2, 3, 5, 10])
def test_should_detect_the_transitive_injection_when_its_restriction_was_skolemised_by_the_store(
    scope_kernels: dict[str, Kernel], tmp_path: Path, hops: int
) -> None:
    case = next(case for case in INJECTIONS if case.family == "transitive" and case.hops == hops)
    kernel = scope_kernels["closure_index"]
    with open_kernel_store(tmp_path / "store", kernel) as store:
        seed_accepted(store, "chain", case.store)
        pending = append_pending(store, "delta", case.delta)
        entry = store.record_entry(pending)
        assert entry is not None and b"/.well-known/genid/" in (store.content(entry.content_sha256 or "") or b"")
        codec = TermCodec()
        delta = stored_delta(store, pending, codec)
        assert not [term for triple in delta for term in triple if "/.well-known/genid/" in str(term)]
        extracted = kernel.extract(store, delta, (pending,), codec)
        dl_graph = extracted.scope.dl_graph()
        assert not [term for triple in dl_graph for term in triple if "/.well-known/genid/" in str(term)]
        assert kernel.reason(dl_graph).outcome == OUTCOME_INCONSISTENT
