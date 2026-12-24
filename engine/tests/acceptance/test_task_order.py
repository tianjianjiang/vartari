"""The order of tasks, and the next task derived from it: an open task with no open direct predecessor.

Resume question "next-action". The order relation is reused by IRI: gist:precedesDirectly of gist 14.1.0, with the
domain and the range obo:IAO_0000005 (the range of dev:hasTask) stated by vartari, since gist states neither.
No record states that a task is next: the typed query derives it from the orders on the user channel between
current tasks and from dev:completesTask.
"""

import contextlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, RDFS, Namespace, URIRef
from rdflib.namespace import SKOS

from tests.acceptance.support import OM, PREFIXES, answered, batch, new_iri, propose, situation, typing
from vartari import api, cli
from vartari.kernel.gate import Kernel
from vartari.ontology import DEVELOPMENT_NAME
from vartari.store.chain import Verdict
from vartari.store.store import Store

DEV = Namespace("https://w3id.org/vartari/development#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
GIST = Namespace("https://w3id.org/semanticarts/ns/ontology/gist/")
ORDER_RELATION = GIST.precedesDirectly
TASK_RELATION = DEV.hasTask
TASK_CLASS = OBO.IAO_0000005
COMPLETION_RELATION = DEV.completesTask
MODEL_CHANNEL = str(OM.modelChannel)
USER_CHANNEL = str(OM.userChannel)
SESSION_ID = "s-task-order"
QUERY_PREFIXES = f"{PREFIXES}PREFIX dev: <{DEV}>\nPREFIX gist: <{GIST}>\n"
NEXT_TASKS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ "
    "?assertion om:relationshipType dev:hasTask ; om:relationshipObject ?task . "
    "FILTER NOT EXISTS { ?closure om:relationshipType dev:completesTask ; om:relationshipObject ?task ; "
    "om:channel om:userChannel . FILTER NOT EXISTS { ?laterClosure om:hasEarlierVersion ?closure . } } "
    "FILTER NOT EXISTS { ?order om:relationshipType gist:precedesDirectly ; om:relationshipSubject ?earlier ; "
    "om:relationshipObject ?task ; om:channel om:userChannel . "
    "FILTER NOT EXISTS { ?laterOrder om:hasEarlierVersion ?order . } "
    "?earlierTask om:relationshipType dev:hasTask ; om:relationshipObject ?earlier . "
    "FILTER NOT EXISTS { ?laterEarlierTask om:hasEarlierVersion ?earlierTask . } "
    "FILTER NOT EXISTS { ?earlierClosure om:relationshipType dev:completesTask ; om:relationshipObject ?earlier ; "
    "om:channel om:userChannel . FILTER NOT EXISTS { ?laterEarlierClosure om:hasEarlierVersion ?earlierClosure . } } } }"
)
ORDERS_QUERY = f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType gist:precedesDirectly . }}"
RANGE_DEFECT = f"{ORDER_RELATION}'s range {TASK_CLASS}"
DOMAIN_DEFECT = f"{ORDER_RELATION}'s domain {TASK_CLASS}"
SELF_ORDER_DEFECT = "directly precedes itself"
RESUME_QUESTION_KEY = "next-action"


@dataclass(frozen=True)
class OrderedSession:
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


def accepted(kernel: Kernel, store: Store, what: str, *graphs: rdflib.Graph) -> None:
    result = propose(kernel, store, batch(*graphs))
    if result.verdict is not Verdict.ACCEPTED:
        pytest.fail(f"the gate refused the {what}: {result.to_json()}")


def task(assertion: str, instruction: str, objective: str) -> list[rdflib.Graph]:
    return [
        typing(objective, [TASK_CLASS]),
        situation(assertion, [instruction], TASK_RELATION, api.STORE_USER_IRI, URIRef(objective)),
    ]


def order(
    assertion: str, sources: list[str], earlier: str, later: str, previous: str | None = None
) -> list[rdflib.Graph]:
    return [
        typing(earlier, [TASK_CLASS]),
        typing(later, [TASK_CLASS]),
        situation(assertion, sources, ORDER_RELATION, earlier, URIRef(later), previous=previous),
    ]


def ordered_by_the_user(
    kernel: Kernel, store: Store, repository: Path, reading: str, proposed: dict[str, tuple[str, str]]
) -> dict[str, str]:
    question = unit(kernel, store, repository, f"{reading} Is that the order?", "model")
    firsts = {confirmed: new_iri() for confirmed in proposed}
    for confirmed, (earlier, later) in proposed.items():
        accepted(kernel, store, "order read by the model", *order(firsts[confirmed], [question], earlier, later))
    act = unit(kernel, store, repository, "yes", "user", responds_to=question)
    for confirmed, (earlier, later) in proposed.items():
        accepted(
            kernel,
            store,
            "order confirmed by the user",
            *order(confirmed, [act], earlier, later, previous=firsts[confirmed]),
        )
    return {"question": question, "act": act}


def completion(assertion: str, source: str, objective: str, previous: str | None = None) -> rdflib.Graph:
    return situation(assertion, [source], COMPLETION_RELATION, api.STORE_USER_IRI, URIRef(objective), previous=previous)


def closed_by_the_user(kernel: Kernel, store: Store, repository: Path, objective: str, name: str) -> dict[str, str]:
    report = unit(kernel, store, repository, f"The {name} task is done. Close it?", "model")
    first, confirmed = new_iri(), new_iri()
    accepted(kernel, store, f"model report that {name} is done", completion(first, report, objective))
    act = unit(kernel, store, repository, "yes", "user", responds_to=report)
    accepted(kernel, store, f"user closure of {name}", completion(confirmed, act, objective, previous=first))
    return {"report": report, "act": act}


def recorded_session(kernel: Kernel, store: Store, repository: Path) -> OrderedSession:
    units = {
        "research": unit(kernel, store, repository, "research the vocabulary for the order of tasks", "user"),
        "build": unit(kernel, store, repository, "build the typed query for the next task", "user"),
        "check": unit(kernel, store, repository, "run the resume check on a copy of the store", "user"),
        "tidy": unit(kernel, store, repository, "tidy the fixture names", "user"),
        "order": unit(kernel, store, repository, "research first, then build, then the resume check", "user"),
    }
    tasks = {name: new_iri() for name in ("research", "build", "check", "tidy")}
    assertions = {name: new_iri() for name in ("research", "build", "check", "tidy", "research-build", "build-check")}
    for name, objective in tasks.items():
        accepted(kernel, store, f"task {name}", *task(assertions[name], units[name], objective))
    confirmation = ordered_by_the_user(
        kernel,
        store,
        repository,
        "Research first, then build, then the resume check.",
        {
            assertions["research-build"]: (tasks["research"], tasks["build"]),
            assertions["build-check"]: (tasks["build"], tasks["check"]),
        },
    )
    units["order-question"], units["order-confirmation"] = confirmation["question"], confirmation["act"]
    return OrderedSession(units, tasks, assertions)


def next_tasks(kernel: Kernel, store: Store) -> dict[str, tuple[frozenset[str], str | None]]:
    return answered(api.query_answers(kernel, store, NEXT_TASKS_QUERY).rows)


def shared(kernel: Kernel) -> cli.KernelOpener:
    @contextlib.contextmanager
    def opened() -> Iterator[Kernel]:
        yield kernel

    return opened


def test_should_declare_the_order_relation_as_a_relationship_type_between_objective_specifications(
    fixture_ontology: Path,
) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / DEVELOPMENT_NAME, format="turtle")
    stated = set(graph.predicate_objects(ORDER_RELATION))
    assert {
        (RDF.type, OWL.ObjectProperty),
        (RDF.type, OM.RelationshipType),
        (RDFS.domain, TASK_CLASS),
        (RDFS.range, TASK_CLASS),
    } <= stated
    assert (RDF.type, OWL.TransitiveProperty) not in stated
    assert (TASK_CLASS, RDF.type, OWL.Class) in graph


def test_should_order_tasks_without_a_superclass_or_a_second_type_for_the_task_class(fixture_ontology: Path) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / DEVELOPMENT_NAME, format="turtle")
    assert list(graph.objects(TASK_CLASS, RDFS.subClassOf)) == []


def test_should_answer_the_open_tasks_with_no_open_predecessor_as_the_next_tasks(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    session = recorded_session(kernel, store, repository)
    assert next_tasks(kernel, store) == {
        session.assertions["research"]: (frozenset({session.units["research"]}), MODEL_CHANNEL),
        session.assertions["tidy"]: (frozenset({session.units["tidy"]}), MODEL_CHANNEL),
    }


def test_should_derive_the_following_task_as_next_when_the_user_closes_its_predecessor(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    session = recorded_session(kernel, store, repository)
    closed_by_the_user(kernel, store, repository, session.tasks["research"], "research")
    after_research = set(next_tasks(kernel, store))
    closed_by_the_user(kernel, store, repository, session.tasks["build"], "build")
    after_build = set(next_tasks(kernel, store))
    assert after_research == {session.assertions["build"], session.assertions["tidy"]}
    assert after_build == {session.assertions["check"], session.assertions["tidy"]}


def test_should_keep_the_following_task_waiting_when_only_the_model_reports_its_predecessor_done(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    session = recorded_session(kernel, store, repository)
    report = unit(kernel, store, repository, "The research task is done.", "model")
    accepted(kernel, store, "model report", completion(new_iri(), report, session.tasks["research"]))
    assert set(next_tasks(kernel, store)) == {session.assertions["research"], session.assertions["tidy"]}


def test_should_answer_every_open_task_as_next_when_no_order_is_recorded(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    first = unit(kernel, store, repository, "research the vocabulary for the order of tasks", "user")
    second = unit(kernel, store, repository, "tidy the fixture names", "user")
    assertions = {"first": new_iri(), "second": new_iri()}
    accepted(kernel, store, "first task", *task(assertions["first"], first, new_iri()))
    accepted(kernel, store, "second task", *task(assertions["second"], second, new_iri()))
    assert set(next_tasks(kernel, store)) == set(assertions.values())


def test_should_cite_the_unit_that_confirms_the_order_in_the_order_situations(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    session = recorded_session(kernel, store, repository)
    orders = answered(api.query_answers(kernel, store, ORDERS_QUERY).rows)
    assert orders == {
        session.assertions["research-build"]: (frozenset({session.units["order-confirmation"]}), USER_CHANNEL),
        session.assertions["build-check"]: (frozenset({session.units["order-confirmation"]}), USER_CHANNEL),
    }


def test_should_leave_an_open_task_next_when_an_objective_that_is_no_task_is_ordered_before_it(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    instruction = unit(kernel, store, repository, "build the typed query for the next task", "user")
    build, vocabulary = new_iri(), new_iri()
    assertion, order_assertion = new_iri(), new_iri()
    accepted(kernel, store, "task build", *task(assertion, instruction, build))
    confirmation = ordered_by_the_user(
        kernel,
        store,
        repository,
        "The vocabulary comes before the typed query.",
        {order_assertion: (vocabulary, build)},
    )
    orders = answered(api.query_answers(kernel, store, ORDERS_QUERY).rows)
    assert orders == {order_assertion: (frozenset({confirmation["act"]}), USER_CHANNEL)}
    assert set(next_tasks(kernel, store)) == {assertion}


def test_should_change_no_next_task_when_only_a_model_unit_states_an_order(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    first = unit(kernel, store, repository, "research the vocabulary for the order of tasks", "user")
    second = unit(kernel, store, repository, "build the typed query for the next task", "user")
    research, build = new_iri(), new_iri()
    assertions = {"research": new_iri(), "build": new_iri()}
    accepted(kernel, store, "task research", *task(assertions["research"], first, research))
    accepted(kernel, store, "task build", *task(assertions["build"], second, build))
    reading = unit(kernel, store, repository, "The research comes first, then the build.", "model")
    order_assertion = new_iri()
    accepted(kernel, store, "order read by the model", *order(order_assertion, [reading], research, build))
    orders = answered(api.query_answers(kernel, store, ORDERS_QUERY).rows)
    assert orders == {order_assertion: (frozenset({reading}), MODEL_CHANNEL)}
    assert set(next_tasks(kernel, store)) == set(assertions.values())


@pytest.mark.parametrize(
    ("case", "later_classes"),
    [
        ("accepted control: the later task typed as an objective specification", [TASK_CLASS]),
        ("untyped later task", []),
        ("later one typed as a concept", [SKOS.Concept]),
    ],
)
def test_should_reject_an_order_whose_later_task_is_not_an_objective_specification(
    case: str, later_classes: list[URIRef], kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "research first, then build", "user")
    earlier, later = new_iri(), new_iri()
    graphs = [typing(earlier, [TASK_CLASS])]
    if later_classes:
        graphs.append(typing(later, later_classes))
    result = propose(
        kernel, store, batch(*graphs, situation(new_iri(), [source], ORDER_RELATION, earlier, URIRef(later)))
    )
    if case.startswith("accepted control"):
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
    else:
        assert result.verdict is Verdict.REJECTED, result.to_json()
        details = [reason["detail"] for reason in result.to_json()["reasons"]]
        assert len(details) == 1 and RANGE_DEFECT in details[0], details


def test_should_reject_an_order_whose_earlier_task_is_not_an_objective_specification(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "research first, then build", "user")
    earlier, later = new_iri(), new_iri()
    result = propose(
        kernel,
        store,
        batch(
            typing(earlier, [SKOS.Concept]),
            typing(later, [TASK_CLASS]),
            situation(new_iri(), [source], ORDER_RELATION, earlier, URIRef(later)),
        ),
    )
    assert result.verdict is Verdict.REJECTED, result.to_json()
    details = [reason["detail"] for reason in result.to_json()["reasons"]]
    assert len(details) == 1 and DOMAIN_DEFECT in details[0], details


def test_should_reject_a_task_ordered_before_itself(kernel: Kernel, store: Store, repository: Path) -> None:
    source = unit(kernel, store, repository, "research first, then research", "user")
    objective = new_iri()
    result = propose(
        kernel,
        store,
        batch(
            typing(objective, [TASK_CLASS]),
            situation(new_iri(), [source], ORDER_RELATION, objective, URIRef(objective)),
        ),
    )
    assert result.verdict is Verdict.REJECTED, result.to_json()
    details = [reason["detail"] for reason in result.to_json()["reasons"]]
    assert len(details) == 1 and SELF_ORDER_DEFECT in details[0], details
    assert api.query_answers(kernel, store, ORDERS_QUERY).rows == []


def test_should_answer_the_next_action_resume_question_through_the_query_command(
    kernel: Kernel, tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as opened:
        session = recorded_session(kernel, opened, repository)
        closure = closed_by_the_user(kernel, opened, repository, session.tasks["research"], "research")
    question = {
        "key": RESUME_QUESTION_KEY,
        "typed_query": NEXT_TASKS_QUERY,
        "source_units": [session.units["build"], session.units["tidy"]],
        "excluded_units": [session.units["research"], session.units["check"], closure["report"], closure["act"]],
        "write_side_misses": [],
    }
    with contextlib.chdir(repository):
        code = cli.main(["query", question["typed_query"], "--store", str(root)], open_kernel=shared(kernel))
    answer = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_OK, answer
    cited = {source for row in answer["assertions"] for source in row["sources"]}
    assert question["typed_query"]
    assert set(question["source_units"]) - cited == set()
    assert set(question["excluded_units"]) & cited == set()
    assert question["write_side_misses"] == []
