"""The goal term: dev:hasGoal from om:Agent to obo:IAO_0000005."""

from pathlib import Path

from rdflib import Namespace, URIRef

from tests.acceptance.support import PREFIXES, batch, new_iri, propose, situation, typing
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.ontology import DEVELOPMENT_NAME, ONTOLOGY_HASH_FILES, ontology_hash
from vartari.store.chain import Verdict

DEV = Namespace("https://w3id.org/vartari/development#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
GOAL_TEXT = "the development's memory lives in vartari alone"
GOALS_QUERY = (
    f"{PREFIXES}PREFIX dev: <{DEV}>\nSELECT ?assertion WHERE {{ ?assertion om:relationshipType dev:hasGoal . }}"
)
GOAL_UNITS_QUERY = (
    f"{PREFIXES}PREFIX dev: <{DEV}>\nPREFIX prov: <http://www.w3.org/ns/prov#>\n"
    "SELECT ?unit WHERE { ?assertion om:relationshipType dev:hasGoal ; prov:wasDerivedFrom ?unit . }"
)


def test_should_hash_the_development_vocabulary_with_the_ontology(fixture_ontology: Path) -> None:
    assert DEVELOPMENT_NAME in ONTOLOGY_HASH_FILES
    assert (fixture_ontology / DEVELOPMENT_NAME).is_file()
    assert ontology_hash(fixture_ontology) != ontology_hash(), "the fixture copy appends its own TBox terms"


def test_should_accept_a_validated_goal_as_a_situation_derived_from_the_confirming_units(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        [proposal] = api.propose_text(kernel, store, GOAL_TEXT, "model", repository, "s-1").records
        [act] = api.propose_text(kernel, store, "b", "user", repository, "s-1", responds_to=proposal).records
        goal = str(DEV.goalSelfContainedMemory)
        first = new_iri()
        confirmed = new_iri()
        proposed = propose(
            kernel,
            store,
            batch(
                typing(goal, [OBO.IAO_0000005]),
                situation(first, [proposal], DEV.hasGoal, api.STORE_USER_IRI, URIRef(goal)),
            ),
        )
        assert proposed.verdict is Verdict.ACCEPTED, proposed.to_json()
        after_proposal = api.query_answers(kernel, store, GOALS_QUERY).rows
        result = propose(
            kernel,
            store,
            situation(confirmed, [act], DEV.hasGoal, api.STORE_USER_IRI, URIRef(goal), previous=first),
        )
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
        rows = api.query_answers(kernel, store, GOALS_QUERY).rows
        units = api.query_answers(kernel, store, GOAL_UNITS_QUERY).rows
    assert [(row["assertion"], row["channel"].rsplit("#", 1)[-1]) for row in after_proposal] == [
        (first, "modelChannel")
    ]
    assert [(row["assertion"], row["channel"].rsplit("#", 1)[-1]) for row in rows] == [(confirmed, "userChannel")]
    assert rows[0]["sources"] == [act]
    assert {(row["unit"], row.get("respondsTo")) for row in units} == {(act, proposal), (proposal, None)}


def test_should_reject_a_goal_whose_object_is_not_an_objective_specification(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        [unit] = api.propose_text(kernel, store, GOAL_TEXT, "user", repository, "s-1").records
        goal = str(DEV.goalWithoutType)
        result = propose(kernel, store, situation(new_iri(), [unit], DEV.hasGoal, api.STORE_USER_IRI, URIRef(goal)))
        assert result.verdict is Verdict.REJECTED, result.to_json()
        assert api.query_answers(kernel, store, GOALS_QUERY).rows == []
