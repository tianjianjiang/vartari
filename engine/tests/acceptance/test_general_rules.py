"""General rules: which rules the user stated for every later step, answered from typed assertions through the ontology.

A general rule is a typed assertion, not a dialogue act: ISO 24617-2 has no rule function, so the unit keeps its act
(Instruct or none) and the rule is an om:RelationshipSituation whose relationship type is dev:hasRule, from the user
agent to an individual of obo:IAO_0000055 'rule'. A one-off instruction is a dev:hasTask on an objective specification
and never answers this question.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, RDFS, Namespace, URIRef

from tests.acceptance.support import OM, PREFIXES, batch, new_iri, propose, situation, typing
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.ontology import DEVELOPMENT_NAME
from vartari.store.chain import Verdict
from vartari.store.store import Store

DEV = Namespace("https://w3id.org/vartari/development#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
RULE_RELATION = DEV.hasRule
RULE_CLASS = OBO.IAO_0000055
OBJECTIVE_CLASS = OBO.IAO_0000005
SESSION_ID = "s-general-rules"
RULES_QUERY = (
    f"{PREFIXES}PREFIX dev: <{DEV}>\nSELECT ?assertion WHERE {{ ?assertion om:relationshipType <{RULE_RELATION}> . }}"
)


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


def rule(
    assertion: str, sources: list[str], target: str, previous: str | None = None, channel: URIRef | None = None
) -> rdflib.Graph:
    return situation(assertion, sources, RULE_RELATION, api.STORE_USER_IRI, URIRef(target), previous, channel)


def test_should_declare_the_rule_relation_as_a_relationship_type_from_agent_to_rule(fixture_ontology: Path) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / DEVELOPMENT_NAME, format="turtle")
    assert (RULE_CLASS, RDF.type, OWL.Class) in graph
    assert {
        (RDF.type, OWL.ObjectProperty),
        (RDF.type, OM.RelationshipType),
        (RDFS.domain, OM.Agent),
        (RDFS.range, RULE_CLASS),
    } <= set(graph.predicate_objects(RULE_RELATION))


def test_should_reject_a_rule_that_states_the_user_channel_without_the_users_confirmation(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "Just always follow the principles!", "user")
    target = new_iri()
    result = propose(
        kernel, store, batch(typing(target, [RULE_CLASS]), rule(new_iri(), [source], target, channel=OM.userChannel))
    )
    assert result.verdict is Verdict.REJECTED, result.to_json()
    only_reason(result, CHANNEL_DEFECT)
    assert api.query_answers(kernel, store, RULES_QUERY).rows == []


@pytest.mark.parametrize(
    ("case", "target_classes"),
    [
        ("accepted control: target typed as a rule", [RULE_CLASS]),
        ("untyped target", []),
        ("target typed as an objective specification", [OBJECTIVE_CLASS]),
    ],
)
def test_should_reject_a_rule_whose_target_is_not_a_rule(
    case: str, target_classes: list[URIRef], kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "do not be fixated at full text search of natural language!", "user")
    target = new_iri()
    graphs = [typing(target, target_classes)] if target_classes else []
    result = propose(kernel, store, batch(*graphs, rule(new_iri(), [source], target)))
    if case.startswith("accepted control"):
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
    else:
        assert result.verdict is Verdict.REJECTED, result.to_json()
        only_reason(result, f"{RULE_RELATION}'s range")


def test_should_reject_a_rule_with_no_source_unit(kernel: Kernel, store: Store, repository: Path) -> None:
    unit(kernel, store, repository, "Always write test first.", "user")
    target = new_iri()
    result = propose(kernel, store, batch(typing(target, [RULE_CLASS]), rule(new_iri(), [], target)))
    assert result.verdict is Verdict.REJECTED, result.to_json()
    only_reason(result, SOURCE_DEFECT)
