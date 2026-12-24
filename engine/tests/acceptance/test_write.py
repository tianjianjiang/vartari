from collections.abc import Callable
from pathlib import Path

import pytest
from rdflib import URIRef
from rdflib.namespace import PROV

from tests.acceptance.support import (
    DERIVATION_TERM,
    FIXTURE,
    NO_INTERPRETATION,
    batch,
    derivation_rejections,
    dl_rejections,
    interpretation_findings,
    new_iri,
    ontology_with,
    ontology_without,
    propose,
    reason_texts,
    record_reasons,
    task_status,
    typing,
    written_graph,
)
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.states import RecordState

USER_WORDS = "the next task is the kernel, written test first"
Derivation = Callable[[str, str], list[str]]
TASK_KINDS = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix fixture: <https://example.org/fixture#> .
fixture:ReviewTask a owl:Class ; rdfs:subClassOf fixture:Task .
fixture:DraftTask a owl:Class ; rdfs:subClassOf fixture:Task .
"""
TASK_KINDS_ARE_DISJOINT = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix fixture: <https://example.org/fixture#> .
fixture:ReviewTask owl:disjointWith fixture:DraftTask .
"""


def test_should_accept_a_typed_assertion_derived_directly_from_a_verbatim_user_unit(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        [unit] = api.propose_text(kernel, store, USER_WORDS, "user", repository, "s-1").records
        assertion = new_iri()
        task = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(assertion, [unit], task, FIXTURE.potentialStatus))
        result = propose(kernel, store, graph)
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
        assert assertion in result.records
        assert store.state(assertion).state is RecordState.ACCEPTED
        assert api.unit_text(store, unit) == USER_WORDS
        assert (URIRef(assertion), PROV.wasDerivedFrom, URIRef(unit)) in written_graph(store)
        assert interpretation_findings(store, root) == NO_INTERPRETATION


def no_derivation(unit: str, accepted_assertion: str) -> list[str]:
    return []


def never_written_record(unit: str, accepted_assertion: str) -> list[str]:
    return [new_iri()]


def accepted_assertion_only(unit: str, accepted_assertion: str) -> list[str]:
    return [accepted_assertion]


def derivation_outcome(kernel: Kernel, root: Path, repository: Path, derivation: Derivation) -> tuple[str, dict]:
    with api.open_store(root, kernel) as store:
        [unit] = api.propose_text(kernel, store, USER_WORDS, "user", repository, "s-1").records
        task = new_iri()
        upstream = new_iri()
        graph = batch(typing(task, [FIXTURE.Task]), task_status(upstream, [unit], task, FIXTURE.potentialStatus))
        upstream_verdict = propose(kernel, store, graph).verdict
        assertion = new_iri()
        graph = task_status(assertion, derivation(unit, upstream), task, FIXTURE.activeStatus, previous=upstream)
        result = propose(kernel, store, graph)
        state = store.state(assertion).state
        findings = interpretation_findings(store, root)
    return assertion, {"upstream": upstream_verdict, "payload": result.to_json(), "state": state, "findings": findings}


DERIVATIONS = [no_derivation, never_written_record, accepted_assertion_only]


@pytest.mark.parametrize("derivation", DERIVATIONS)
def test_should_reject_by_shacl_an_assertion_without_derivation_from_an_accepted_unit(
    tmp_path: Path, repository: Path, kernel: Kernel, derivation: Derivation
) -> None:
    assertion, outcome = derivation_outcome(kernel, tmp_path / "store", repository, derivation)
    payload = outcome["payload"]
    assert outcome["upstream"] is Verdict.ACCEPTED
    assert payload["verdict"] == str(Verdict.REJECTED), payload
    assert assertion in payload["rejected"]
    assert outcome["state"] is RecordState.REJECTED
    assert derivation_rejections(payload, assertion), payload
    assert outcome["findings"] == NO_INTERPRETATION


@pytest.mark.parametrize("derivation", DERIVATIONS)
def test_should_accept_the_same_assertion_once_the_ontology_states_no_derivation_rule(
    tmp_path: Path, repository: Path, kernel: Kernel, derivation: Derivation
) -> None:
    full, full_outcome = derivation_outcome(kernel, tmp_path / "full", repository, derivation)
    rule_reasons = reason_texts(derivation_rejections(full_outcome["payload"], full))
    ontology = ontology_without(tmp_path, [DERIVATION_TERM])
    with Kernel.open(ontology) as stripped:
        assertion, outcome = derivation_outcome(stripped, tmp_path / "stripped", repository, derivation)
    payload = outcome["payload"]
    assert rule_reasons, full_outcome["payload"]
    assert outcome["upstream"] is Verdict.ACCEPTED
    assert payload["verdict"] == str(Verdict.ACCEPTED), payload
    assert outcome["state"] is RecordState.ACCEPTED
    assert rule_reasons.isdisjoint(reason_texts(record_reasons(payload, assertion)))
    assert outcome["findings"] == NO_INTERPRETATION


def disjoint_task_outcome(tmp_path: Path, repository: Path, axioms: str) -> tuple[str, api.ProposeResult, RecordState]:
    ontology = ontology_with(tmp_path, axioms)
    with Kernel.open(ontology) as extended, api.open_store(tmp_path / "store", extended) as store:
        [unit] = api.propose_text(extended, store, USER_WORDS, "user", repository, "s-1").records
        assertion = new_iri()
        task = new_iri()
        kinds = typing(task, [FIXTURE.ReviewTask, FIXTURE.DraftTask])
        result = propose(extended, store, batch(kinds, task_status(assertion, [unit], task, FIXTURE.activeStatus)))
        state = store.state(assertion).state
    return assertion, result, state


def test_should_reject_by_owl_reasoning_an_assertion_whose_task_has_disjoint_kinds(
    tmp_path: Path, repository: Path
) -> None:
    assertion, result, state = disjoint_task_outcome(tmp_path, repository, TASK_KINDS + TASK_KINDS_ARE_DISJOINT)
    payload = result.to_json()
    assert result.verdict is Verdict.REJECTED, payload
    assert assertion in payload["rejected"]
    assert state is RecordState.REJECTED
    assert dl_rejections(payload), payload


def test_should_accept_the_same_task_kinds_when_the_disjointness_axiom_is_absent(
    tmp_path: Path, repository: Path
) -> None:
    assertion, result, state = disjoint_task_outcome(tmp_path, repository, TASK_KINDS)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    assert assertion in result.records
    assert state is RecordState.ACCEPTED
