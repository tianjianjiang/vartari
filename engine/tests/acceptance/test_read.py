from pathlib import Path

import pytest

from tests.acceptance.support import (
    FIXTURE,
    FROM_A_CLOSED_PORT,
    FROM_NAMED_A_CLOSED_PORT,
    NO_INTERPRETATION,
    OM,
    PREFIXES,
    SERVICE_TO_A_CLOSED_PORT,
    TASK_STATUSES,
    answered,
    batch,
    interpretation_findings,
    new_iri,
    ontology_with,
    propose,
    task_status,
    typing,
)
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.read import QueryShapeError
from vartari.store.chain import Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store

USER_WORDS = "the kernel task is open"
RETRACTION_WORDS = "retract that one, it was wrong from the start"
REVIEW_AND_WORK_CLASSES = """
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix fixture: <https://example.org/fixture#> .
fixture:ReviewTask a owl:Class .
fixture:Work a owl:Class .
"""
REVIEW_TASK_IS_WORK = """
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix fixture: <https://example.org/fixture#> .
fixture:ReviewTask rdfs:subClassOf fixture:Work .
"""
REVIEW_TASK_PARTICIPANTS = (
    f"{PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipSubject ?task . ?task a fixture:ReviewTask . }}"
)
TASK_PARTICIPANTS = (
    f"{PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipSubject ?task . ?task a fixture:Task . }}"
)
WORK_PARTICIPANTS = (
    f"{PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipSubject ?task . ?task a fixture:Work . }}"
)


def accepted(kernel: Kernel, store: Store, unit: str, task: str, previous: str | None = None) -> str:
    assertion = new_iri()
    graph = task_status(assertion, [unit], task, FIXTURE.activeStatus, previous=previous)
    if previous is None:
        graph = batch(typing(task, [FIXTURE.Task]), graph)
    result = propose(kernel, store, graph)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return assertion


def test_should_answer_with_current_accepted_assertions_and_their_source_units_only(
    tmp_path: Path, repository: Path, kernel: Kernel, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        [unit] = api.propose_text(kernel, store, USER_WORDS, "user", repository, "s-1").records
        [act] = api.propose_text(kernel, store, RETRACTION_WORDS, "user", repository, "s-1").records
        current = accepted(kernel, store, unit, new_iri())
        revised_task = new_iri()
        superseded = accepted(kernel, store, unit, revised_task)
        revision = accepted(kernel, store, unit, revised_task, previous=superseded)
        retracted = accepted(kernel, store, unit, new_iri())
        kernel.retract(store, [retracted], act, api.STORE_USER_IRI)
        pending = new_iri()
        pending_task = new_iri()
        graph = batch(
            typing(pending_task, [FIXTURE.Task]), task_status(pending, [unit], pending_task, FIXTURE.activeStatus)
        )
        timed_out = propose(impatient_kernel, store, graph)
        assert timed_out.verdict is Verdict.TIMEOUT, timed_out.to_json()
        assert store.state(pending).state is RecordState.PENDING
        assert store.state(retracted).state is RecordState.RETRACTED
        rows = api.query_answers(kernel, store, TASK_STATUSES).rows
        assert interpretation_findings(store, root) == NO_INTERPRETATION
    expected = {iri: (frozenset({unit}), str(OM.modelChannel)) for iri in (current, revision)}
    assert answered(rows) == expected
    assert len(rows) == len(expected)


def test_should_keep_a_participant_type_after_the_assertion_whose_batch_typed_it_is_superseded(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        [unit] = api.propose_text(kernel, store, USER_WORDS, "user", repository, "s-1").records
        task = new_iri()
        superseded = accepted(kernel, store, unit, task)
        revision = accepted(kernel, store, unit, task, previous=superseded)
        rows = api.query_answers(kernel, store, TASK_PARTICIPANTS).rows
    assert answered(rows) == {revision: (frozenset({unit}), str(OM.modelChannel))}
    assert len(rows) == 1


def review_task_answers(tmp_path: Path, repository: Path, axiom: str) -> dict:
    ontology = ontology_with(tmp_path, REVIEW_AND_WORK_CLASSES + axiom)
    with Kernel.open(ontology) as extended, api.open_store(tmp_path / "store", extended) as store:
        [unit] = api.propose_text(extended, store, USER_WORDS, "user", repository, "s-1").records
        assertion = new_iri()
        task = new_iri()
        kinds = typing(task, [FIXTURE.Task, FIXTURE.ReviewTask])
        result = propose(extended, store, batch(kinds, task_status(assertion, [unit], task, FIXTURE.activeStatus)))
        return {
            "assertion": assertion,
            "unit": unit,
            "result": result,
            "review": api.query_answers(extended, store, REVIEW_TASK_PARTICIPANTS).rows,
            "work": api.query_answers(extended, store, WORK_PARTICIPANTS).rows,
        }


def test_should_answer_a_superclass_query_with_subclass_instances_through_the_tbox_axiom(
    tmp_path: Path, repository: Path
) -> None:
    answers = review_task_answers(tmp_path, repository, REVIEW_TASK_IS_WORK)
    assert answers["result"].verdict is Verdict.ACCEPTED, answers["result"].to_json()
    expected = {answers["assertion"]: (frozenset({answers["unit"]}), str(OM.modelChannel))}
    assert answered(answers["review"]) == expected
    assert answered(answers["work"]) == expected


def test_should_not_answer_a_superclass_query_with_an_accepted_instance_when_the_subclass_axiom_is_absent(
    tmp_path: Path, repository: Path
) -> None:
    answers = review_task_answers(tmp_path, repository, "")
    assert answers["result"].verdict is Verdict.ACCEPTED, answers["result"].to_json()
    expected = {answers["assertion"]: (frozenset({answers["unit"]}), str(OM.modelChannel))}
    assert answered(answers["review"]) == expected
    assert answers["work"] == []


def test_should_refuse_a_query_with_a_service_pattern_before_any_evaluation(tmp_path: Path, kernel: Kernel) -> None:
    with api.open_store(tmp_path / "store", kernel) as store, pytest.raises(QueryShapeError, match="SERVICE"):
        api.query_answers(kernel, store, SERVICE_TO_A_CLOSED_PORT)


@pytest.mark.parametrize("sparql", [FROM_A_CLOSED_PORT, FROM_NAMED_A_CLOSED_PORT], ids=["from", "from-named"])
def test_should_refuse_a_query_with_a_dataset_clause_before_any_evaluation(
    tmp_path: Path, kernel: Kernel, sparql: str
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store, pytest.raises(QueryShapeError, match="FROM"):
        api.query_answers(kernel, store, sparql)


def test_should_answer_a_unit_query_with_the_verbatim_text_of_each_unit(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    words = "punch thru for the kernel and mvp, remember?"
    with api.open_store(tmp_path / "store", kernel) as store:
        written = api.propose_text(kernel, store, words, "user", repository, "s-text")
        [unit] = written.records
        found = api.query_answers(kernel, store, f"{PREFIXES}SELECT ?unit WHERE {{ ?unit a om:DiscourseUnit . }}")
    assert found.key == "units"
    assert [(row["unit"], row["text"]) for row in found.rows] == [(unit, words)]
