from pathlib import Path

import pytest
import rdflib
from rdflib import RDF, Namespace, URIRef
from rdflib.namespace import PROV

from tests.acceptance.support import dialogue_act, turtle
from tests.api.conftest import git_repository
from vartari.api import ProposeResult, open_store, propose_text, propose_turtle, query_answers
from vartari.kernel.gate import Kernel
from vartari.read import QueryShapeError
from vartari.store.chain import Verdict
from vartari.store.store import Store

OM = Namespace("https://w3id.org/vartari/ontology#")
FIXTURE = Namespace("https://example.org/fixture#")
TASK = URIRef("urn:x:task")
STATUSES = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\n"
    "PREFIX fixture: <https://example.org/fixture#>\n"
    "SELECT ?assertion WHERE { ?assertion om:relationshipType fixture:hasStatus . }"
)
UNITS = "PREFIX om: <https://w3id.org/vartari/ontology#>\nSELECT ?assertion WHERE { ?assertion a om:DiscourseUnit . }"
NO_ANSWER_VARIABLE = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\nSELECT ?record WHERE { ?record a om:DiscourseUnit . }"
)
TWO_ANSWER_VARIABLES = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\n"
    "SELECT ?annotation ?unit WHERE { ?annotation om:annotates ?unit . }"
)
ANNOTATIONS = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\nSELECT ?annotation WHERE { ?annotation om:annotates ?unit . }"
)
INFORM_ACTS = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\n"
    "SELECT ?annotation WHERE { ?annotation om:dialogueAct ?act . ?act a om:Inform . }"
)
CONFIRMATIONS = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\n"
    "SELECT ?unit WHERE { ?unit om:form om:confirmationActForm ; om:respondsTo ?proposal . "
    "?proposal om:channel om:modelChannel . }"
)


def status(
    assertion: str,
    sources: list[str],
    previous: str | None = None,
    typed: bool = True,
    channel: URIRef | None = None,
) -> str:
    graph = rdflib.Graph()
    node = URIRef(assertion)
    graph.add((node, RDF.type, OM.RelationshipSituation))
    graph.add((node, OM.relationshipType, FIXTURE.hasStatus))
    graph.add((node, OM.relationshipSubject, TASK))
    graph.add((node, OM.relationshipObject, FIXTURE.activeStatus))
    for source in sources:
        graph.add((node, PROV.wasDerivedFrom, URIRef(source)))
    if previous is not None:
        graph.add((node, OM.previousVersion, URIRef(previous)))
    if channel is not None:
        graph.add((node, OM.channel, channel))
    if typed:
        graph.add((TASK, RDF.type, FIXTURE.Task))
    return turtle(graph)


def write(kernel: Kernel, root: Path, repository: Path, channels: list[str]) -> tuple[object, list[str]]:
    store = open_store(root, kernel)
    units = [
        propose_text(kernel, store, f"unit {channel}", channel, repository, "s-1").records[0] for channel in channels
    ]
    return store, units


def confirm(kernel: Kernel, store: Store, repository: Path, unit: str) -> str:
    return propose_text(kernel, store, "ok", "user", repository, "s-1", responds_to=unit).records[0]


def confirmed_version(
    kernel: Kernel, root: Path, channel: URIRef | None = None
) -> tuple[ProposeResult, str, str, list]:
    repository = git_repository(root / "repo")
    store, [model_unit] = write(kernel, root / "store", repository, ["model"])
    with store:
        first, second = kernel.mint(), kernel.mint()
        assert propose_turtle(kernel, store, status(first, [model_unit])).verdict is Verdict.ACCEPTED
        act = confirm(kernel, store, repository, model_unit)
        revision = status(second, [act], previous=first, typed=False, channel=channel)
        result = propose_turtle(kernel, store, revision)
        rows = query_answers(kernel, store, STATUSES).rows
    return result, act, second, rows


def test_should_answer_an_assertion_with_its_sources_and_the_lowest_derived_channel(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    store, units = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user", "model"])
    with store:
        assertion = stub_kernel.mint()
        assert propose_turtle(stub_kernel, store, status(assertion, units)).verdict is Verdict.ACCEPTED
        rows = query_answers(stub_kernel, store, STATUSES).rows
    assert rows == [{"assertion": assertion, "sources": sorted(units), "channel": str(OM.modelChannel)}]


def test_should_leave_out_an_assertion_that_an_accepted_revision_supersedes(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    store, [unit] = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store:
        first, second = stub_kernel.mint(), stub_kernel.mint()
        assert propose_turtle(stub_kernel, store, status(first, [unit])).verdict is Verdict.ACCEPTED
        revision = status(second, [unit], previous=first, typed=False)
        assert propose_turtle(stub_kernel, store, revision).verdict is Verdict.ACCEPTED
        rows = query_answers(stub_kernel, store, STATUSES).rows
    assert [row["assertion"] for row in rows] == [second]


def test_should_answer_assertions_only_even_when_the_query_selects_other_records(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    store, _ = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store:
        rows = query_answers(stub_kernel, store, UNITS).rows
    assert rows == []


def test_should_refuse_a_query_that_selects_no_answer_variable(tmp_path: Path, stub_kernel: Kernel) -> None:
    store, _ = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store, pytest.raises(QueryShapeError, match=r"\?assertion, \?annotation or \?unit"):
        query_answers(stub_kernel, store, NO_ANSWER_VARIABLE)


def test_should_refuse_a_query_that_selects_more_than_one_answer_variable(tmp_path: Path, stub_kernel: Kernel) -> None:
    store, _ = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store, pytest.raises(QueryShapeError, match="only one"):
        query_answers(stub_kernel, store, TWO_ANSWER_VARIABLES)


def test_should_answer_an_accepted_annotation_with_the_unit_it_annotates_its_function_and_its_channel(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    repository = git_repository(tmp_path / "repo")
    store, [user_unit, model_unit] = write(stub_kernel, tmp_path / "store", repository, ["user", "model"])
    function = OM.Instruct
    with store:
        accepted, refused = stub_kernel.mint(), stub_kernel.mint()
        assert propose_turtle(stub_kernel, store, turtle(dialogue_act(accepted, user_unit, function))).verdict is (
            Verdict.ACCEPTED
        )
        assert propose_turtle(stub_kernel, store, turtle(dialogue_act(refused, model_unit, function))).verdict is (
            Verdict.REJECTED
        )
        rows = query_answers(stub_kernel, store, ANNOTATIONS).rows
    assert rows == [
        {"annotation": accepted, "annotates": user_unit, "dialogueAct": str(function), "channel": str(OM.modelChannel)}
    ]


def test_should_answer_a_disagreement_act_to_an_inform_query_with_the_stated_function_class(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    repository = git_repository(tmp_path / "repo")
    store, [inform_unit] = write(stub_kernel, tmp_path / "store", repository, ["user"])
    with store:
        disagreement_unit = propose_text(
            stub_kernel, store, "no, that reading is wrong", "user", repository, "s-1"
        ).records[0]
        inform, disagreement = stub_kernel.mint(), stub_kernel.mint()
        for annotation, unit, function in (
            (inform, inform_unit, OM.Inform),
            (disagreement, disagreement_unit, OM.Disagreement),
        ):
            graph = turtle(dialogue_act(annotation, unit, function))
            assert propose_turtle(stub_kernel, store, graph).verdict is Verdict.ACCEPTED
        rows = query_answers(stub_kernel, store, INFORM_ACTS).rows
    assert sorted(rows, key=lambda row: row["annotation"]) == sorted(
        [
            {
                "annotation": inform,
                "annotates": inform_unit,
                "dialogueAct": str(OM.Inform),
                "channel": str(OM.modelChannel),
            },
            {
                "annotation": disagreement,
                "annotates": disagreement_unit,
                "dialogueAct": str(OM.Disagreement),
                "channel": str(OM.modelChannel),
            },
        ],
        key=lambda row: row["annotation"],
    )


def test_should_answer_a_confirmation_act_with_the_unit_it_responds_to_and_its_channel(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    repository = git_repository(tmp_path / "repo")
    store, [model_unit, user_unit] = write(stub_kernel, tmp_path / "store", repository, ["model", "user"])
    with store:
        act = confirm(stub_kernel, store, repository, model_unit)
        confirm(stub_kernel, store, repository, user_unit)
        rows = query_answers(stub_kernel, store, CONFIRMATIONS).rows
    assert rows == [{"unit": act, "respondsTo": model_unit, "channel": str(OM.userChannel), "text": "ok"}]


def test_should_refuse_a_query_that_is_not_sparql(tmp_path: Path, stub_kernel: Kernel) -> None:
    store, _ = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store, pytest.raises(QueryShapeError, match="not SPARQL"):
        query_answers(stub_kernel, store, "SELECT ?assertion WHERE {")


def test_should_reject_a_model_derived_revision_of_a_user_derived_assertion(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    store, [user_unit, model_unit] = write(
        stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user", "model"]
    )
    with store:
        first, second = stub_kernel.mint(), stub_kernel.mint()
        assert propose_turtle(stub_kernel, store, status(first, [user_unit])).verdict is Verdict.ACCEPTED
        revision = status(second, [model_unit], previous=first, typed=False)
        refused = propose_turtle(stub_kernel, store, revision).to_json()
        rows = query_answers(stub_kernel, store, STATUSES).rows
    assert refused["verdict"] == str(Verdict.REJECTED)
    assert any("below every source of its previous version" in reason["detail"] for reason in refused["reasons"])
    assert [row["assertion"] for row in rows] == [first]


def test_should_answer_the_model_channel_for_an_assertion_derived_only_from_user_words(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    store, [unit] = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store:
        assertion = stub_kernel.mint()
        assert propose_turtle(stub_kernel, store, status(assertion, [unit])).verdict is Verdict.ACCEPTED
        rows = query_answers(stub_kernel, store, STATUSES).rows
    assert rows == [{"assertion": assertion, "sources": [unit], "channel": str(OM.modelChannel)}]


@pytest.mark.parametrize("channel", [None, OM.userChannel], ids=["derived", "stated"])
def test_should_answer_the_user_channel_for_a_version_derived_from_a_confirmation_act_of_its_model_unit(
    tmp_path: Path, stub_kernel: Kernel, channel: URIRef | None
) -> None:
    result, act, second, rows = confirmed_version(stub_kernel, tmp_path, channel)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    assert rows == [{"assertion": second, "sources": [act], "channel": str(OM.userChannel)}]


def test_should_reject_a_stated_user_channel_on_an_assertion_derived_from_user_words_without_a_confirmation(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    store, [unit] = write(stub_kernel, tmp_path / "store", git_repository(tmp_path / "repo"), ["user"])
    with store:
        assertion = stub_kernel.mint()
        refused = propose_turtle(stub_kernel, store, status(assertion, [unit], channel=OM.userChannel)).to_json()
    assert refused["verdict"] == str(Verdict.REJECTED)
    assert any("confirmation act" in reason["detail"] for reason in refused["reasons"]), refused


def test_should_reject_a_stated_model_channel_on_a_version_derived_from_a_confirmation_act_of_its_model_unit(
    tmp_path: Path, stub_kernel: Kernel
) -> None:
    result, *_ = confirmed_version(stub_kernel, tmp_path, OM.modelChannel)
    refused = result.to_json()
    assert refused["verdict"] == str(Verdict.REJECTED)
    assert any("matches no source it was derived from" in reason["detail"] for reason in refused["reasons"]), refused
