"""Task status from the dialogue: current and completed tasks, closed only by the user's confirmation act.

The task relation and the completion relation are dev:hasTask and dev:completesTask of ontology/development.ttl; a
rename is one edit to the constants below.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import rdflib
from rdflib import Namespace, URIRef

from tests.acceptance.support import (
    INSTRUCT,
    PREFIXES,
    answered,
    batch,
    dialogue_act,
    function_class,
    new_iri,
    propose,
    situation,
    typing,
)
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.store import Store

DEV = Namespace("https://w3id.org/vartari/development#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
TASK_RELATION = DEV.hasTask
TASK_CLASS = OBO.IAO_0000005
COMPLETION_RELATION = DEV.completesTask
USER_CHANNEL = "https://w3id.org/vartari/ontology#userChannel"
MODEL_CHANNEL = "https://w3id.org/vartari/ontology#modelChannel"
SESSION_ID = "s-task-status"
QUERY_PREFIXES = f"{PREFIXES}PREFIX dev: <{DEV}>\nPREFIX prov: <http://www.w3.org/ns/prov#>\n"
CLOSED_BY_USER = (
    f"?closure om:relationshipType <{COMPLETION_RELATION}> ; om:relationshipObject ?task ; om:channel om:userChannel ."
)
TASKS_QUERY = f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType <{TASK_RELATION}> . }}"
CURRENT_TASKS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType <{TASK_RELATION}> ; "
    f"om:relationshipObject ?task . FILTER NOT EXISTS {{ {CLOSED_BY_USER} }} }}"
)
COMPLETED_TASKS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType <{TASK_RELATION}> ; "
    f"om:relationshipObject ?task . {CLOSED_BY_USER} }}"
)
CLOSURES_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType <{COMPLETION_RELATION}> ; "
    f"om:channel om:userChannel . }}"
)
COMPLETIONS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType <{COMPLETION_RELATION}> . }}"
)
SITUATIONS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion a om:RelationshipSituation ; "
    "prov:wasDerivedFrom ?unit . ?unit a om:DiscourseUnit . }"
)
ANSWER_QUERIES = (TASKS_QUERY, CURRENT_TASKS_QUERY, COMPLETED_TASKS_QUERY, CLOSURES_QUERY, COMPLETIONS_QUERY)


@dataclass(frozen=True)
class TaskSession:
    units: dict[str, str]
    tasks: dict[str, str]
    assertions: dict[str, str]


@pytest.fixture
def store(tmp_path: Path, kernel: Kernel) -> Iterator[Store]:
    with api.open_store(tmp_path / "store", kernel) as opened:
        yield opened


def unit(
    kernel: Kernel, store: Store, repository: Path, text: str, channel: str, responds_to: str | None = None
) -> str:
    result = api.propose_text(kernel, store, text, channel, repository, SESSION_ID, responds_to=responds_to)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    [record] = result.records
    return record


def annotated_as_instruction(kernel: Kernel, store: Store, instruction: str) -> None:
    result = propose(kernel, store, dialogue_act(new_iri(), instruction, function_class(kernel.tbox, INSTRUCT)))
    assert result.verdict is Verdict.ACCEPTED, result.to_json()


def accepted(kernel: Kernel, store: Store, what: str, *graphs: rdflib.Graph) -> None:
    result = propose(kernel, store, batch(*graphs))
    if result.verdict is not Verdict.ACCEPTED:
        pytest.fail(f"the gate refused the {what}: {result.to_json()}")


def task_situation(assertion: str, instruction: str, task: str) -> list[rdflib.Graph]:
    return [
        typing(task, [TASK_CLASS]),
        situation(assertion, [instruction], TASK_RELATION, api.STORE_USER_IRI, URIRef(task)),
    ]


def completion_situation(
    assertion: str, source: str, completion: str, task: str, previous: str | None = None
) -> rdflib.Graph:
    return situation(assertion, [source], COMPLETION_RELATION, completion, URIRef(task), previous=previous)


def recorded_session(kernel: Kernel, store: Store, repository: Path) -> TaskSession:
    units: dict[str, str] = {}
    units["u1"] = unit(kernel, store, repository, "write the dataset-clause guard", "user")
    units["m1"] = unit(kernel, store, repository, "Guard committed as 8a6e4f2. Close the guard task?", "model")
    units["u2"] = unit(kernel, store, repository, "ok", "user", responds_to=units["m1"])
    units["u3"] = unit(kernel, store, repository, "write the resume questions and run them red", "user")
    units["m2"] = unit(
        kernel, store, repository, "Plan: step 1 resume questions red; step 2 vocabulary research", "model"
    )
    units["u4"] = unit(kernel, store, repository, "yes", "user", responds_to=units["m2"])
    units["u5"] = unit(kernel, store, repository, "Resume", "user")
    units["m3"] = unit(kernel, store, repository, "Task u3 is done.", "model")
    for instruction in ("u1", "u3", "u5"):
        annotated_as_instruction(kernel, store, units[instruction])
    tasks = {"u1": new_iri(), "u3": new_iri()}
    completions = {"u1": api.STORE_USER_IRI, "u3": api.STORE_USER_IRI}
    assertions = {name: new_iri() for name in ("task u1", "task u3", "done u1 v1", "done u1 v2", "done u3 v1")}
    accepted(kernel, store, "task from u1", *task_situation(assertions["task u1"], units["u1"], tasks["u1"]))
    accepted(kernel, store, "task from u3", *task_situation(assertions["task u3"], units["u3"], tasks["u3"]))
    accepted(
        kernel,
        store,
        "completion of u1's task from m1",
        completion_situation(assertions["done u1 v1"], units["m1"], completions["u1"], tasks["u1"]),
    )
    accepted(
        kernel,
        store,
        "completion of u1's task confirmed by u2",
        completion_situation(
            assertions["done u1 v2"], units["u2"], completions["u1"], tasks["u1"], previous=assertions["done u1 v1"]
        ),
    )
    accepted(
        kernel,
        store,
        "completion of u3's task reported by m3",
        completion_situation(assertions["done u3 v1"], units["m3"], completions["u3"], tasks["u3"]),
    )
    return TaskSession(units, tasks, assertions)


def rows(kernel: Kernel, store: Store, sparql: str) -> dict[str, tuple[frozenset[str], str | None]]:
    return answered(api.query_answers(kernel, store, sparql).rows)


def test_should_answer_the_current_task_from_the_open_task_instruction_only(
    repository: Path, kernel: Kernel, store: Store
) -> None:
    session = recorded_session(kernel, store, repository)
    current = rows(kernel, store, CURRENT_TASKS_QUERY)
    assert current == {session.assertions["task u3"]: (frozenset({session.units["u3"]}), MODEL_CHANNEL)}


def test_should_answer_completed_tasks_citing_the_instruction_and_the_confirmation_act(
    repository: Path, kernel: Kernel, store: Store
) -> None:
    session = recorded_session(kernel, store, repository)
    completed = rows(kernel, store, COMPLETED_TASKS_QUERY)
    closures = rows(kernel, store, CLOSURES_QUERY)
    assert completed == {session.assertions["task u1"]: (frozenset({session.units["u1"]}), MODEL_CHANNEL)}
    assert closures == {session.assertions["done u1 v2"]: (frozenset({session.units["u2"]}), USER_CHANNEL)}


def test_should_not_close_a_task_when_the_user_approves_a_plan(repository: Path, kernel: Kernel, store: Store) -> None:
    session = recorded_session(kernel, store, repository)
    completed = rows(kernel, store, COMPLETED_TASKS_QUERY)
    cited = {
        source for query in ANSWER_QUERIES for sources, _ in rows(kernel, store, query).values() for source in sources
    }
    assert session.assertions["task u3"] not in completed
    assert session.assertions["task u3"] in rows(kernel, store, CURRENT_TASKS_QUERY)
    assert cited.isdisjoint({session.units["m2"], session.units["u4"]})


def test_should_not_answer_a_non_task_instruction_as_a_task(repository: Path, kernel: Kernel, store: Store) -> None:
    session = recorded_session(kernel, store, repository)
    tasks = rows(kernel, store, TASKS_QUERY)
    cited = {
        source for query in ANSWER_QUERIES for sources, _ in rows(kernel, store, query).values() for source in sources
    }
    assert {sources for sources, _ in tasks.values()} == {
        frozenset({session.units["u1"]}),
        frozenset({session.units["u3"]}),
    }
    assert session.units["u5"] not in cited


def test_should_keep_a_model_report_of_completion_on_the_model_channel(
    repository: Path, kernel: Kernel, store: Store
) -> None:
    session = recorded_session(kernel, store, repository)
    completions = rows(kernel, store, COMPLETIONS_QUERY)
    assert completions == {
        session.assertions["done u1 v2"]: (frozenset({session.units["u2"]}), USER_CHANNEL),
        session.assertions["done u3 v1"]: (frozenset({session.units["m3"]}), MODEL_CHANNEL),
    }


def test_should_cite_a_relationship_situation_derived_from_its_unit_in_every_answer(
    repository: Path, kernel: Kernel, store: Store
) -> None:
    session = recorded_session(kernel, store, repository)
    situations = set(rows(kernel, store, SITUATIONS_QUERY))
    answers = {
        assertion: sources for query in ANSWER_QUERIES for assertion, (sources, _) in rows(kernel, store, query).items()
    }
    assert answers
    assert set(answers) <= situations
    assert all(sources and sources <= set(session.units.values()) for sources in answers.values())


def test_should_refuse_a_model_unit_that_responds_to_a_user_instruction(
    repository: Path, kernel: Kernel, store: Store
) -> None:
    instruction = unit(kernel, store, repository, "write the dataset-clause guard", "user")
    result = api.propose_text(
        kernel, store, "Guard committed.", "model", repository, SESSION_ID, responds_to=instruction
    )
    assert result.verdict is Verdict.REJECTED, result.to_json()
