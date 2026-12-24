import hashlib
import shutil
from collections.abc import Iterator
from pathlib import Path

import pyshacl
import pytest
import rdflib
from rdflib import RDF, Literal, URIRef
from rdflib.namespace import SH

from tests.kernel.conftest import ConsistentDl
from tests.kernel.support import (
    OM,
    ExampleSplit,
    nt_bytes,
    open_kernel_store,
    seed_accepted,
    split_example,
    turtle_graph,
)
from tests.store.support import ONTOLOGY_SHA256, opaque_iri, record_check
from vartari.kernel.gate import Candidate, CheckOutcome, Kernel, RefusedKindError
from vartari.kernel.hermit_client import DlResult, HermitClient
from vartari.kernel.out_of_graph import FILL_IN, KERNEL_GENERATED, NOT_NTRIPLES, QUOTE, RECORD_IDENTITY
from vartari.kernel.write_profile import PROFILE_CLASS_EXPRESSION
from vartari.ontology import ONTOLOGY_DIR, ONTOLOGY_HASH_FILES, ontology_hash
from vartari.store.chain import EventKind, Verdict, is_opaque_iri
from vartari.store.states import RecordState
from vartari.store.store import Store

EXAMPLE_ORDER = ("unit_model_output", "unit_lives", "unit_revoke", "annotation_revoke")
ANNOTATION_NAME = "annotation_revoke"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class SlowDl:
    def __init__(self, clock: FakeClock, seconds: float) -> None:
        self.clock = clock
        self.seconds = seconds

    def check(self, body: str, timeout_s: float) -> DlResult:
        self.clock.now += self.seconds
        return DlResult(consistent=None, timed_out=True)

    def close(self) -> None:
        return None


class TinyTimeoutDl:
    def __init__(self, client: HermitClient) -> None:
        self.client = client

    def check(self, body: str, timeout_s: float) -> DlResult:
        return self.client.check_body(body, "whole", timeout_s=0.0001)

    def close(self) -> None:
        return None


@pytest.fixture(scope="module")
def split(stub_kernels: dict[str, Kernel]) -> ExampleSplit:
    return split_example(stub_kernels["khop1"].tbox, EXAMPLE_ORDER)


def renamed(graph: rdflib.Graph, old: str, new: str) -> rdflib.Graph:
    copy = rdflib.Graph()
    for triple in graph:
        copy.add(tuple(URIRef(new) if term == URIRef(old) else term for term in triple))
    return copy


def seed_units(store: Store, split: ExampleSplit) -> None:
    seed_accepted(store, "context", split.context)
    for record in split.records:
        if record.kind is not EventKind.LAYER1_UNIT:
            continue
        store._append(EventKind.LAYER1_UNIT, record.iri, split.texts[record.iri].encode())
        store._append(
            EventKind.UNIT_DESCRIPTION,
            opaque_iri(f"gate-description-{record.name}"),
            nt_bytes(record.graph),
            (record.iri,),
        )
        record_check(store, opaque_iri(f"gate-unit-check-{record.name}"), record.iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)


def extraction_graph(split: ExampleSplit, record_iri: str, extra: str = "") -> rdflib.Graph:
    annotation = next(record for record in split.records if record.name == ANNOTATION_NAME)
    graph = renamed(annotation.graph, annotation.iri, record_iri)
    graph += turtle_graph(extra)
    return graph


def unit_candidate(split: ExampleSplit, record_iri: str, extra: str = "") -> Candidate:
    unit = split.records[0]
    description = renamed(unit.graph, unit.iri, record_iri)
    description += turtle_graph(extra)
    return Candidate(
        EventKind.LAYER1_UNIT, split.texts[unit.iri].encode(), record_iri=record_iri, description=nt_bytes(description)
    )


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


def check_body(store: Store, outcome: CheckOutcome) -> rdflib.Graph:
    entry = outcome.check_entry
    return rdflib.Graph().parse(data=(store.content(entry.content_sha256) or b"").decode(), format="nt")


def test_should_mint_an_opaque_record_iri_when_the_gate_appends_a_candidate(
    stub_kernel: Kernel, context_store: Store
) -> None:
    outcome = stub_kernel.propose(context_store, Candidate(EventKind.ONTOLOGY_ASSERTION, b""))
    assert is_opaque_iri(outcome.record_iri)
    assert context_store.record_entry(outcome.record_iri) is not None


def test_should_accept_a_conforming_annotation_and_append_a_check_result_with_the_loaded_hash(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    outcome = propose_annotation(stub_kernel, context_store, split)
    assert outcome.violations == ()
    assert outcome.verdict is Verdict.ACCEPTED and outcome.state is RecordState.ACCEPTED
    assert outcome.check_entry.ontology_sha256 == stub_kernel.ontology_sha256 == ontology_hash()
    assert outcome.scope == "khop1"
    assert context_store.state(outcome.record_iri).state is RecordState.ACCEPTED
    assert (None, OM.checkOutcome, OM.passed) in check_body(context_store, outcome)


def test_should_accept_a_unit_and_hold_its_description_beside_it(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    outcome = stub_kernel.propose(context_store, unit_candidate(split, stub_kernel.mint()))
    assert outcome.verdict is Verdict.ACCEPTED and outcome.state is RecordState.ACCEPTED
    kinds = [entry.kind for entry in context_store.entries()[-3:]]
    assert kinds == [EventKind.LAYER1_UNIT, EventKind.UNIT_DESCRIPTION, EventKind.CHECK_RESULT]
    assert context_store.match(f"<{outcome.record_iri}>", None, None, frozenset({RecordState.ACCEPTED}))
    assert context_store.lexical("example conversation", 20)


def test_should_write_a_check_result_body_that_conforms_to_the_check_result_shape(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    outcome = propose_annotation(stub_kernel, context_store, split)
    body = check_body(context_store, outcome)
    data = rdflib.Graph()
    data += stub_kernel.tbox
    data += body
    data += extraction_graph(split, outcome.record_iri)
    _, report, _ = pyshacl.validate(data, shacl_graph=stub_kernel.shapes, inference="none", advanced=True)
    check_iri = URIRef(outcome.check_entry.record_iri)
    failing = {
        str(report.value(result, SH.sourceShape)).rsplit("#", 1)[-1]
        for result in report.objects(None, SH.result)
        if report.value(result, SH.focusNode) == check_iri
    }
    assert not failing & {"CheckResultShape", "KernelRecordShape"}
    assert set(body.subjects(RDF.type, OM.CheckResult)) == {check_iri}
    assert body.value(check_iri, OM.checkedAgainst) == Literal(f"sha256:{stub_kernel.ontology_sha256}")
    used = {term for triple in body for term in triple if isinstance(term, URIRef) and str(term).startswith(str(OM))}
    assert used <= stub_kernel.facts.terms


def test_should_keep_the_loaded_hash_when_the_ontology_files_change_after_open(
    tmp_path: Path, split: ExampleSplit
) -> None:
    ontology = tmp_path / "ontology"
    ontology.mkdir()
    for name in ONTOLOGY_HASH_FILES:
        shutil.copy(ONTOLOGY_DIR / name, ontology / name)
    kernel = Kernel.open(ontology, dl=ConsistentDl())
    try:
        loaded = kernel.ontology_sha256
        (ontology / "shapes.ttl").write_bytes((ontology / "shapes.ttl").read_bytes() + b"\n# changed\n")
        assert ontology_hash(ontology) != loaded
        with open_kernel_store(tmp_path / "store", kernel) as store:
            seed_units(store, split)
            outcome = propose_annotation(kernel, store, split)
        assert outcome.check_entry.ontology_sha256 == loaded
    finally:
        kernel.close()


def test_should_keep_a_rejected_candidate_for_audit_when_shacl_fails(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    record_iri = stub_kernel.mint()
    graph = extraction_graph(split, record_iri)
    graph.remove((URIRef(record_iri), OM.dialogueAct, None))
    outcome = stub_kernel.propose(
        context_store, Candidate(EventKind.ANNOTATION, nt_bytes(graph), record_iri=record_iri)
    )
    assert outcome.verdict is Verdict.REJECTED and outcome.state is RecordState.REJECTED
    assert outcome.level == 0 and any(violation.check == "shacl" for violation in outcome.violations)
    entry = context_store.record_entry(record_iri)
    assert entry is not None and context_store.content(entry.content_sha256 or "") is not None
    assert context_store.match(f"<{record_iri}>", None, None, frozenset({RecordState.ACCEPTED})) == []
    body = check_body(context_store, outcome)
    assert (URIRef(outcome.check_entry.record_iri), OM.checkOutcome, OM.failed) in body
    assert body.value(URIRef(outcome.check_entry.record_iri), OM.contradictionLevel) == Literal(0)


def test_should_record_a_rejected_candidate_by_the_hash_of_its_raw_bytes_when_it_is_not_ntriples(
    stub_kernel: Kernel, context_store: Store
) -> None:
    raw = b"<urn:x:a> this is not n-triples zqxrawneedle\n"
    outcome = stub_kernel.propose(context_store, Candidate(EventKind.ANNOTATION, raw))
    assert outcome.verdict is Verdict.REJECTED and outcome.state is RecordState.REJECTED
    assert [violation.check for violation in outcome.violations] == [NOT_NTRIPLES]
    entry = context_store.record_entry(outcome.record_iri)
    assert entry is not None and entry.content_sha256 is None
    body = check_body(context_store, outcome)
    digest = hashlib.sha256(raw).hexdigest()
    assert body.value(URIRef(outcome.record_iri), OM.contentAddress) == Literal(f"sha256:{digest}")
    assert outcome.check_entry.ontology_sha256 == stub_kernel.ontology_sha256
    assert not [path for path in context_store.files() if path.exists() and b"zqxrawneedle" in path.read_bytes()]


def test_should_hold_a_unit_whose_description_is_not_ntriples(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    candidate = unit_candidate(split, stub_kernel.mint())
    broken = Candidate(EventKind.LAYER1_UNIT, candidate.body, record_iri=candidate.record_iri, description=b"<a> b c")
    outcome = stub_kernel.propose(context_store, broken)
    assert outcome.verdict is Verdict.REJECTED and outcome.state is RecordState.HELD_FOR_REINGESTION
    assert [violation.check for violation in outcome.violations] == [NOT_NTRIPLES]


@pytest.mark.parametrize(
    "kind",
    [
        EventKind.CHECK_RESULT,
        EventKind.RETRACTION,
        EventKind.ERASURE,
        EventKind.SUSPECTED_FILL_IN,
        EventKind.RETRY,
        EventKind.CONTEST_MARK,
        EventKind.UNIT_DESCRIPTION,
    ],
)
def test_should_refuse_a_candidate_whose_kind_is_not_a_gated_layer(
    stub_kernel: Kernel, context_store: Store, kind: EventKind
) -> None:
    before = len(context_store.entries())
    with pytest.raises(RefusedKindError):
        stub_kernel.propose(context_store, Candidate(kind, b""))
    assert len(context_store.entries()) == before


def test_should_reject_a_candidate_that_types_a_node_as_a_kernel_record(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    outcome = propose_annotation(stub_kernel, context_store, split, "<urn:x:forged> a om:Retraction .")
    assert outcome.verdict is Verdict.REJECTED
    assert KERNEL_GENERATED in {violation.check for violation in outcome.violations}


def test_should_reject_a_candidate_whose_record_node_differs_from_the_minted_iri(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    body = nt_bytes(extraction_graph(split, stub_kernel.mint()))
    outcome = stub_kernel.propose(context_store, Candidate(EventKind.ANNOTATION, body))
    assert outcome.verdict is Verdict.REJECTED
    assert [violation.check for violation in outcome.violations] == [RECORD_IDENTITY]


def test_should_reject_an_annotation_when_its_fragment_hash_does_not_match_the_unit_text(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    record_iri = stub_kernel.mint()
    graph = extraction_graph(split, record_iri)
    for quote in list(graph.subjects(RDF.type, OM.Quote)):
        graph.set((quote, OM.fragmentHash, Literal("sha256:" + "0" * 64)))
    outcome = stub_kernel.propose(
        context_store, Candidate(EventKind.ANNOTATION, nt_bytes(graph), record_iri=record_iri)
    )
    assert outcome.verdict is Verdict.REJECTED
    assert {violation.check for violation in outcome.violations} == {QUOTE}


def test_should_mark_a_suspected_fill_in_when_a_revision_adds_an_unquoted_value(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    first = propose_annotation(stub_kernel, context_store, split)
    assert first.verdict is Verdict.ACCEPTED
    record_iri = stub_kernel.mint()
    graph = extraction_graph(split, record_iri)
    graph += turtle_graph(f'<{record_iri}> rdfs:comment "zqx filled in value" .')
    retry = stub_kernel.propose(
        context_store,
        Candidate(EventKind.ANNOTATION, nt_bytes(graph), record_iri=record_iri, retry_of=first.record_iri),
    )
    assert retry.verdict is Verdict.REJECTED and retry.fill_in_iri is not None
    assert [violation.check for violation in retry.violations] == [FILL_IN]
    entry = context_store.record_entry(retry.fill_in_iri)
    assert entry is not None and entry.kind is EventKind.SUSPECTED_FILL_IN and entry.refs == (record_iri,)
    body = rdflib.Graph().parse(data=(context_store.content(entry.content_sha256 or "") or b"").decode(), format="nt")
    assert body.value(URIRef(retry.fill_in_iri), OM.flaggedValue) == Literal("zqx filled in value")
    assert body.value(URIRef(retry.fill_in_iri), OM.flaggedRecord) == URIRef(record_iri)
    quoted = stub_kernel.propose(
        context_store,
        Candidate(
            EventKind.ANNOTATION,
            nt_bytes(extraction_graph(split, (fresh := stub_kernel.mint()))),
            record_iri=fresh,
            retry_of=first.record_iri,
        ),
    )
    assert quoted.verdict is Verdict.ACCEPTED and quoted.fill_in_iri is None


def test_should_reject_an_annotation_when_its_delta_leaves_owl2_rl_through_a_class_expression(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    extra = "<urn:x:n> a [ a owl:Restriction ; owl:onProperty om:ofUnit ; owl:someValuesFrom om:DiscourseUnit ] ."
    outcome = propose_annotation(stub_kernel, context_store, split, extra)
    assert outcome.verdict is Verdict.REJECTED and outcome.state is RecordState.REJECTED
    assert PROFILE_CLASS_EXPRESSION in {violation.check for violation in outcome.violations}
    assert outcome.deferred_reasons == ()
    assert outcome.check_entry.ontology_sha256 == stub_kernel.ontology_sha256
    assert (None, OM.checkOutcome, OM.failed) in check_body(context_store, outcome)


def test_should_not_return_a_pending_unit_when_lexical_search_runs(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    extra = "<urn:x:n> rdfs:subClassOf om:Quote ."
    outcome = stub_kernel.propose(context_store, unit_candidate(split, stub_kernel.mint(), extra))
    assert outcome.verdict is Verdict.DEFERRED and outcome.state is RecordState.PENDING
    assert outcome.record_iri not in context_store.lexical("example conversation", 50)


def test_should_leave_an_annotation_pending_when_the_shacl_stage_passes_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, split: ExampleSplit
) -> None:
    clock = FakeClock()
    kernel = Kernel.open(dl=ConsistentDl(), clock=clock)
    try:
        original = kernel._gate.check

        def slow_check(*args: object, **kwargs: object) -> object:
            clock.now += 2.5
            return original(*args, **kwargs)

        monkeypatch.setattr(kernel._gate, "check", slow_check)
        with open_kernel_store(tmp_path / "store", kernel) as store:
            seed_units(store, split)
            outcome = propose_annotation(kernel, store, split)
            assert outcome.verdict is Verdict.TIMEOUT and outcome.state is RecordState.PENDING
            assert outcome.level == 0
            assert (None, OM.checkOutcome, OM.timedOut) in check_body(store, outcome)
            later = record_check(store, kernel.mint(), outcome.record_iri, Verdict.ACCEPTED, ONTOLOGY_SHA256)
            assert later.verdict is Verdict.ACCEPTED
            assert store.state(outcome.record_iri).state is RecordState.ACCEPTED
            assert store.verify().ok
    finally:
        kernel.close()


def test_should_stop_before_the_next_shape_when_the_deadline_has_passed(stub_kernel: Kernel) -> None:
    data = turtle_graph("<urn:x:quote> a om:Quote .")
    data += stub_kernel.tbox
    focus = {URIRef("urn:x:quote")}
    stopped = stub_kernel._gate.check(focus, data=data, should_stop=lambda: True)
    assert stopped.timed_out and stopped.validated_focus_nodes == 0
    finished = stub_kernel._gate.check(focus, data=data, should_stop=lambda: False)
    assert not finished.timed_out and not finished.conforms and finished.validated_focus_nodes > 0


def test_should_hold_a_unit_for_reingestion_when_the_check_times_out(tmp_path: Path, split: ExampleSplit) -> None:
    clock = FakeClock()
    kernel = Kernel.open(dl=SlowDl(clock, 3.0), clock=clock)
    try:
        with open_kernel_store(tmp_path / "store", kernel) as store:
            seed_units(store, split)
            outcome = kernel.propose(store, unit_candidate(split, kernel.mint()))
            assert outcome.verdict is Verdict.TIMEOUT and outcome.level == 1
            assert outcome.state is RecordState.HELD_FOR_REINGESTION
            assert outcome.record_iri not in store.lexical("example conversation", 50)
    finally:
        kernel.close()


def test_should_reach_the_unit_shapes_with_the_unit_description_when_a_unit_is_proposed(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    record_iri = stub_kernel.mint()
    candidate = unit_candidate(split, record_iri)
    description = rdflib.Graph().parse(data=(candidate.description or b"").decode(), format="nt")
    description.remove((URIRef(record_iri), OM.observationTime, None))
    broken = Candidate(EventKind.LAYER1_UNIT, candidate.body, record_iri=record_iri, description=nt_bytes(description))
    outcome = stub_kernel.propose(context_store, broken)
    assert outcome.verdict is Verdict.REJECTED and outcome.state is RecordState.HELD_FOR_REINGESTION
    assert any(
        "DiscourseUnitShape" in violation.detail and "observationTime" in violation.detail
        for violation in outcome.violations
    )


def test_should_leave_an_annotation_pending_when_the_dl_server_times_out(
    hermit_kernel: Kernel, tmp_path: Path, split: ExampleSplit
) -> None:
    client = hermit_kernel._dl.client
    respawns = client.respawns
    kernel = Kernel.open(dl=TinyTimeoutDl(client))
    try:
        with open_kernel_store(tmp_path / "store", kernel) as store:
            seed_units(store, split)
            outcome = propose_annotation(kernel, store, split)
            assert outcome.verdict is Verdict.TIMEOUT and outcome.state is RecordState.PENDING
            assert outcome.level == 1
            assert client.respawns == respawns + 1
            after = propose_annotation(hermit_kernel, store, split)
            assert after.verdict is Verdict.ACCEPTED
            assert store.verify().ok
    finally:
        kernel.close()


def test_should_verify_the_chain_after_accepted_rejected_and_timed_out_writes(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    outcomes = [
        propose_annotation(stub_kernel, context_store, split),
        propose_annotation(stub_kernel, context_store, split, "<urn:x:forged> a om:Erasure ."),
        stub_kernel.propose(context_store, Candidate(EventKind.ANNOTATION, b"not n-triples")),
        propose_annotation(stub_kernel, context_store, split, "<urn:x:n> rdfs:subClassOf om:Quote ."),
    ]
    assert context_store.verify().ok
    assert [outcome.verdict for outcome in outcomes] == [
        Verdict.ACCEPTED,
        Verdict.REJECTED,
        Verdict.REJECTED,
        Verdict.DEFERRED,
    ]
    assert {outcome.check_entry.ontology_sha256 for outcome in outcomes} == {stub_kernel.ontology_sha256}


class InconsistentOnSecondCall:
    def __init__(self) -> None:
        self.bodies: list[str] = []

    def check(self, body: str, timeout_s: float) -> DlResult:
        self.bodies.append(body)
        return DlResult(consistent=len(self.bodies) < 2, timed_out=False, unsatisfiable=0)

    def close(self) -> None:
        return None


def test_should_reject_a_candidate_that_is_inconsistent_only_with_its_stored_scope(
    tmp_path: Path, split: ExampleSplit
) -> None:
    dl = InconsistentOnSecondCall()
    kernel = Kernel.open(dl=dl)
    try:
        with open_kernel_store(tmp_path / "store", kernel) as store:
            seed_units(store, split)
            outcome = propose_annotation(kernel, store, split)
    finally:
        kernel.close()
    assert outcome.verdict is Verdict.REJECTED and outcome.level == 2
    assert [violation.check for violation in outcome.violations] == ["dl-level-2"]
    candidate, scope = (set(body.splitlines()) for body in dl.bodies)
    assert candidate < scope


def test_should_report_both_the_missing_quote_and_the_missing_content_quote(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    record_iri = stub_kernel.mint()
    graph = extraction_graph(split, record_iri)
    graph.set((URIRef(record_iri), RDF.type, OM.Annotation))
    for quote in list(graph.objects(URIRef(record_iri), OM.hasQuote)):
        graph.remove((None, None, quote))
        graph.remove((quote, None, None))
    outcome = stub_kernel.propose(
        context_store, Candidate(EventKind.ANNOTATION, nt_bytes(graph), record_iri=record_iri)
    )
    assert outcome.verdict is Verdict.REJECTED
    assert len([violation for violation in outcome.violations if "hasQuote" in violation.detail]) == 2


def test_should_reject_a_unit_that_responds_to_a_unit_without_the_confirmation_act_form(
    stub_kernel: Kernel, context_store: Store, split: ExampleSplit
) -> None:
    record_iri = stub_kernel.mint()
    responds = f"<{record_iri}> om:respondsTo <{split.records[0].iri}> ."
    outcome = stub_kernel.propose(context_store, unit_candidate(split, record_iri, responds))
    assert outcome.verdict is Verdict.REJECTED
    assert any(
        "respondsTo" in violation.detail or "confirmationActForm" in violation.detail
        for violation in outcome.violations
    ), outcome.violations
