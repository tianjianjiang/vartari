"""Decision topics: which decisions the user made on a topic, answered from typed assertions through the ontology."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, RDFS, Namespace, URIRef
from rdflib.namespace import SKOS

from tests.acceptance.support import OM, PREFIXES, answered, batch, new_iri, propose, situation, typing
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.ontology import DEVELOPMENT_NAME
from vartari.store.chain import Verdict
from vartari.store.store import Store

DEV = Namespace("https://w3id.org/vartari/development#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
DECISION_RELATION = DEV.decidesAbout
TOPIC_CLASS = SKOS.Concept
TOPIC_KEYS = {
    "decisions-minimum": DEV.topicMinimumCore,
    "decisions-verification": DEV.topicVerification,
    "decisions-asking": DEV.topicAskingTheUser,
}
USER_CHANNEL = str(OM.userChannel)
MODEL_CHANNEL = str(OM.modelChannel)
SESSION_ID = "s-decision-topics"
DECISIONS_QUERY = f"{PREFIXES}PREFIX dev: <{DEV}>\nSELECT ?assertion WHERE {{ ?assertion om:relationshipType <{DECISION_RELATION}> . }}"


CHANNEL_DEFECT = "ranks above om:modelChannel without human approval"
SOURCE_DEFECT = "prov#wasDerivedFrom MinCountConstraintComponent"


def only_reason(result: object, fragment: str) -> None:
    details = [reason["detail"] for reason in result.to_json()["reasons"]]
    assert len(details) == 1 and fragment in details[0], details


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


def decision(
    assertion: str, sources: list[str], topic: URIRef, previous: str | None = None, channel: URIRef | None = None
) -> rdflib.Graph:
    return situation(assertion, sources, DECISION_RELATION, api.STORE_USER_IRI, topic, previous, channel)


def test_should_declare_the_decision_relation_as_a_relationship_type_from_agent_to_concept(
    fixture_ontology: Path,
) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / DEVELOPMENT_NAME, format="turtle")
    assert {
        (RDF.type, OWL.ObjectProperty),
        (RDF.type, OM.RelationshipType),
        (RDFS.domain, OM.Agent),
        (RDFS.range, TOPIC_CLASS),
    } <= set(graph.predicate_objects(DECISION_RELATION))


def test_should_keep_a_decision_read_from_the_model_on_the_model_channel_until_the_user_confirms(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    topic = TOPIC_KEYS["decisions-verification"]
    unit(kernel, store, repository, "check the criteria", "user")
    proposal = unit(kernel, store, repository, "Proposal: validation weighs more than verification. Agree?", "model")
    first, confirmed = new_iri(), new_iri()
    accepted(kernel, store, "model reading", typing(str(topic), [TOPIC_CLASS]), decision(first, [proposal], topic))
    before = answered(api.query_answers(kernel, store, DECISIONS_QUERY).rows)
    reply = unit(kernel, store, repository, "ok, but weigh them equally", "user")
    unconfirmed = new_iri()
    accepted(kernel, store, "unconfirmed revision", decision(unconfirmed, [reply], topic, previous=first))
    after_reply = answered(api.query_answers(kernel, store, DECISIONS_QUERY).rows)
    act = unit(kernel, store, repository, "yes", "user", responds_to=proposal)
    accepted(kernel, store, "confirmed revision", decision(confirmed, [act], topic, previous=first))
    after_confirmation = answered(api.query_answers(kernel, store, DECISIONS_QUERY).rows)
    assert before == {first: (frozenset({proposal}), MODEL_CHANNEL)}
    assert after_reply == {unconfirmed: (frozenset({reply}), MODEL_CHANNEL)}
    assert after_confirmation[confirmed] == (frozenset({act}), USER_CHANNEL)
    assert after_confirmation[unconfirmed][1] == MODEL_CHANNEL


def test_should_reject_a_decision_that_states_the_user_channel_without_the_users_confirmation(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "Just always follow the principles!", "user")
    topic = TOPIC_KEYS["decisions-asking"]
    result = propose(
        kernel,
        store,
        batch(typing(str(topic), [TOPIC_CLASS]), decision(new_iri(), [source], topic, channel=OM.userChannel)),
    )
    assert result.verdict is Verdict.REJECTED, result.to_json()
    only_reason(result, CHANNEL_DEFECT)
    assert api.query_answers(kernel, store, DECISIONS_QUERY).rows == []


@pytest.mark.parametrize(
    ("case", "topic_classes"),
    [
        ("accepted control: topic typed as a concept", [TOPIC_CLASS]),
        ("untyped topic", []),
        ("topic typed as an objective specification", [OBO.IAO_0000005]),
    ],
)
def test_should_reject_a_decision_whose_topic_is_not_a_concept(
    case: str, topic_classes: list[URIRef], kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "Branch name should be called kernel not core.", "user")
    topic = URIRef(new_iri())
    graphs = [typing(str(topic), topic_classes)] if topic_classes else []
    result = propose(kernel, store, batch(*graphs, decision(new_iri(), [source], topic)))
    if case.startswith("accepted control"):
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
    else:
        assert result.verdict is Verdict.REJECTED, result.to_json()
        only_reason(result, f"{DECISION_RELATION}'s range")


def test_should_reject_a_decision_with_no_source_unit(kernel: Kernel, store: Store, repository: Path) -> None:
    unit(kernel, store, repository, "Restart with the minimum core.", "user")
    topic = TOPIC_KEYS["decisions-minimum"]
    result = propose(kernel, store, batch(typing(str(topic), [TOPIC_CLASS]), decision(new_iri(), [], topic)))
    assert result.verdict is Verdict.REJECTED, result.to_json()
    only_reason(result, SOURCE_DEFECT)
