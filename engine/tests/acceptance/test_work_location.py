"""Where the work is: the repository, the branch and the commit an agent is at, answered from typed assertions.

Resume question "location". Every term is reused by IRI: prov:atLocation and prov:Location (W3C PROV-O),
obo:APOLLO_SV_00000522 source code repository (Information Artifact Ontology), forge:Branch and forge:Commit
(ForgeFed). The names of a branch and a commit stay in the units a situation is derived from.
"""

import contextlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, RDFS, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import PROV, SKOS

from tests.acceptance.support import OM, PREFIXES, answered, batch, new_iri, propose, situation, typing
from vartari import api, cli
from vartari.kernel.gate import Kernel
from vartari.ontology import DEVELOPMENT_NAME
from vartari.store.chain import Verdict
from vartari.store.store import Store

OBO = Namespace("http://purl.obolibrary.org/obo/")
FORGE = Namespace("https://forgefed.org/ns#")
LOCATION_RELATION = PROV.atLocation
LOCATION_CLASS = PROV.Location
REPOSITORY_CLASS = OBO.APOLLO_SV_00000522
BRANCH_CLASS = FORGE.Branch
COMMIT_CLASS = FORGE.Commit
LOCATED_CLASSES = (PROV.Activity, PROV.Agent, PROV.Entity, PROV.InstantaneousEvent)
USER_CHANNEL = str(OM.userChannel)
MODEL_CHANNEL = str(OM.modelChannel)
SESSION_ID = "s-work-location"
QUERY_PREFIXES = f"{PREFIXES}PREFIX prov: <{PROV}>\nPREFIX obo: <{OBO}>\nPREFIX forge: <{FORGE}>\n"
LOCATION_QUERY = f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType prov:atLocation . }}"
KIND_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType prov:atLocation ; "
    "om:relationshipObject ?where . ?where a %s . }"
)
REPOSITORY_QUERY = KIND_QUERY % "obo:APOLLO_SV_00000522"
BRANCH_QUERY = KIND_QUERY % "forge:Branch"
COMMIT_QUERY = KIND_QUERY % "forge:Commit"
RANGE_DEFECT = f"{LOCATION_RELATION}'s range {LOCATION_CLASS}"
DOMAIN_DEFECT = f"is an instance of no class in the union that is {LOCATION_RELATION}'s domain"
RESUME_QUESTION_KEY = "location"


@dataclass(frozen=True)
class LocationSession:
    units: dict[str, str]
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


def location(
    assertion: str, sources: list[str], where: str, previous: str | None = None, channel: URIRef | None = None
) -> rdflib.Graph:
    return situation(assertion, sources, LOCATION_RELATION, api.STORE_USER_IRI, URIRef(where), previous, channel)


def recorded_session(kernel: Kernel, store: Store, repository: Path) -> LocationSession:
    units = {
        "instruction": unit(
            kernel, store, repository, "work in the fixture repository on branch feat/typed-location", "user"
        ),
        "first commit": unit(kernel, store, repository, "Committed on feat/typed-location as 1a2b3c4.", "model"),
        "second commit": unit(kernel, store, repository, "Committed as 5d6e7f8. Is the head now 5d6e7f8?", "model"),
    }
    units["confirmation"] = unit(kernel, store, repository, "yes", "user", responds_to=units["second commit"])
    units["unrelated"] = unit(kernel, store, repository, "the tests come first", "user")
    places = {name: new_iri() for name in ("repository", "branch", "first commit", "second commit")}
    assertions = {name: new_iri() for name in ("repository", "branch", "commit v1", "commit v2", "commit v3")}
    accepted(
        kernel,
        store,
        "repository and branch from the instruction",
        typing(places["repository"], [REPOSITORY_CLASS, LOCATION_CLASS]),
        typing(places["branch"], [BRANCH_CLASS, LOCATION_CLASS]),
        location(assertions["repository"], [units["instruction"]], places["repository"]),
        location(assertions["branch"], [units["instruction"]], places["branch"]),
    )
    accepted(
        kernel,
        store,
        "head commit reported by the model",
        typing(places["first commit"], [COMMIT_CLASS, LOCATION_CLASS]),
        location(assertions["commit v1"], [units["first commit"]], places["first commit"]),
    )
    accepted(
        kernel,
        store,
        "moved head commit reported by the model",
        typing(places["second commit"], [COMMIT_CLASS, LOCATION_CLASS]),
        location(
            assertions["commit v2"], [units["second commit"]], places["second commit"], previous=assertions["commit v1"]
        ),
    )
    accepted(
        kernel,
        store,
        "moved head commit confirmed by the user",
        location(
            assertions["commit v3"], [units["confirmation"]], places["second commit"], previous=assertions["commit v2"]
        ),
    )
    return LocationSession(units, assertions)


def rows(kernel: Kernel, store: Store, sparql: str) -> dict[str, tuple[frozenset[str], str | None]]:
    return answered(api.query_answers(kernel, store, sparql).rows)


def shared(kernel: Kernel) -> cli.KernelOpener:
    @contextlib.contextmanager
    def opened() -> Iterator[Kernel]:
        yield kernel

    return opened


def test_should_declare_the_location_relation_with_the_domain_and_range_its_source_states(
    fixture_ontology: Path,
) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / DEVELOPMENT_NAME, format="turtle")
    domains = list(graph.objects(LOCATION_RELATION, RDFS.domain))
    assert {
        (RDF.type, OWL.ObjectProperty),
        (RDF.type, OM.RelationshipType),
        (RDFS.range, LOCATION_CLASS),
    } <= set(graph.predicate_objects(LOCATION_RELATION))
    assert [set(Collection(graph, graph.value(domain, OWL.unionOf))) for domain in domains] == [set(LOCATED_CLASSES)]


@pytest.mark.parametrize("reused", [LOCATION_CLASS, REPOSITORY_CLASS, BRANCH_CLASS, COMMIT_CLASS])
def test_should_declare_each_reused_class_of_a_place_the_work_is_at(reused: URIRef, fixture_ontology: Path) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / DEVELOPMENT_NAME, format="turtle")
    assert (reused, RDF.type, OWL.Class) in graph
    assert list(graph.objects(reused, RDFS.comment))


def test_should_answer_where_the_work_is_by_repository_branch_and_head_commit(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    session = recorded_session(kernel, store, repository)
    units, assertions = session.units, session.assertions
    assert rows(kernel, store, REPOSITORY_QUERY) == {
        assertions["repository"]: (frozenset({units["instruction"]}), MODEL_CHANNEL)
    }
    assert rows(kernel, store, BRANCH_QUERY) == {
        assertions["branch"]: (frozenset({units["instruction"]}), MODEL_CHANNEL)
    }
    assert rows(kernel, store, COMMIT_QUERY) == {
        assertions["commit v3"]: (frozenset({units["confirmation"]}), USER_CHANNEL)
    }


def test_should_answer_only_the_latest_version_when_the_head_commit_moves(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    session = recorded_session(kernel, store, repository)
    answers = rows(kernel, store, LOCATION_QUERY)
    assert set(answers) == {
        session.assertions["repository"],
        session.assertions["branch"],
        session.assertions["commit v3"],
    }


def test_should_keep_a_location_read_from_the_model_on_the_model_channel_until_the_user_confirms(
    kernel: Kernel, store: Store, repository: Path
) -> None:
    unit(kernel, store, repository, "commit the typed location query", "user")
    report = unit(kernel, store, repository, "Committed as 1a2b3c4. Is the head now 1a2b3c4?", "model")
    commit, first, confirmed = new_iri(), new_iri(), new_iri()
    accepted(
        kernel,
        store,
        "model reading",
        typing(commit, [COMMIT_CLASS, LOCATION_CLASS]),
        location(first, [report], commit),
    )
    before = rows(kernel, store, COMMIT_QUERY)
    act = unit(kernel, store, repository, "yes", "user", responds_to=report)
    accepted(kernel, store, "confirmed version", location(confirmed, [act], commit, previous=first))
    after = rows(kernel, store, COMMIT_QUERY)
    assert before == {first: (frozenset({report}), MODEL_CHANNEL)}
    assert after == {confirmed: (frozenset({act}), USER_CHANNEL)}


@pytest.mark.parametrize(
    ("case", "place_classes"),
    [
        ("accepted control: a branch typed as a location", [BRANCH_CLASS, LOCATION_CLASS]),
        ("accepted control: a folder typed as a location only", [LOCATION_CLASS]),
        ("untyped place", []),
        ("branch not typed as a location", [BRANCH_CLASS]),
        ("commit not typed as a location", [COMMIT_CLASS]),
        ("repository not typed as a location", [REPOSITORY_CLASS]),
    ],
)
def test_should_reject_a_location_whose_object_is_not_typed_as_a_location(
    case: str, place_classes: list[URIRef], kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "work on branch feat/typed-location", "user")
    place = new_iri()
    graphs = [typing(place, place_classes)] if place_classes else []
    result = propose(kernel, store, batch(*graphs, location(new_iri(), [source], place)))
    if case.startswith("accepted control"):
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
    else:
        assert result.verdict is Verdict.REJECTED, result.to_json()
        details = [reason["detail"] for reason in result.to_json()["reasons"]]
        assert len(details) == 1 and RANGE_DEFECT in details[0], details
        assert rows(kernel, store, LOCATION_QUERY) == {}


@pytest.mark.parametrize(
    ("case", "subject_classes"),
    [
        ("accepted control: an entity", [PROV.Entity]),
        ("accepted control: an activity", [PROV.Activity]),
        ("untyped subject", []),
        ("subject typed as a concept", [SKOS.Concept]),
    ],
)
def test_should_reject_a_location_whose_subject_is_outside_the_domain_union(
    case: str, subject_classes: list[URIRef], kernel: Kernel, store: Store, repository: Path
) -> None:
    source = unit(kernel, store, repository, "work on branch feat/typed-location", "user")
    subject, place = new_iri(), new_iri()
    graphs = [typing(place, [BRANCH_CLASS, LOCATION_CLASS])]
    if subject_classes:
        graphs.append(typing(subject, subject_classes))
    result = propose(
        kernel, store, batch(*graphs, situation(new_iri(), [source], LOCATION_RELATION, subject, URIRef(place)))
    )
    if case.startswith("accepted control"):
        assert result.verdict is Verdict.ACCEPTED, result.to_json()
    else:
        assert result.verdict is Verdict.REJECTED, result.to_json()
        details = [reason["detail"] for reason in result.to_json()["reasons"]]
        assert len(details) == 1 and DOMAIN_DEFECT in details[0], details


def test_should_reject_a_location_with_no_source_unit(kernel: Kernel, store: Store, repository: Path) -> None:
    unit(kernel, store, repository, "work on branch feat/typed-location", "user")
    place = new_iri()
    result = propose(
        kernel, store, batch(typing(place, [BRANCH_CLASS, LOCATION_CLASS]), location(new_iri(), [], place))
    )
    assert result.verdict is Verdict.REJECTED, result.to_json()
    details = [reason["detail"] for reason in result.to_json()["reasons"]]
    assert len(details) == 1 and "prov#wasDerivedFrom MinCountConstraintComponent" in details[0], details


def test_should_answer_the_location_resume_question_through_the_query_command(
    kernel: Kernel, tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as opened:
        session = recorded_session(kernel, opened, repository)
    question = {
        "key": RESUME_QUESTION_KEY,
        "typed_query": LOCATION_QUERY,
        "source_units": [session.units["instruction"], session.units["confirmation"]],
        "excluded_units": [session.units["first commit"], session.units["second commit"], session.units["unrelated"]],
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
