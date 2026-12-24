import json
from pathlib import Path

import pytest
import rdflib
from rdflib import OWL, RDF, RDFS, URIRef

from tests.acceptance.support import (
    FIXTURE,
    OM,
    TASK_STATUSES,
    answered,
    batch,
    new_iri,
    propose,
    task_status,
    typing,
)
from tests.acceptance.test_checkpoint import KernelCounter, run
from tests.acceptance.test_mechanical_ingestion import (
    LABEL,
    PREFIXES,
    SESSION_ID,
    SourceRecord,
    assistant_message,
    typed_message,
)
from vartari import api
from vartari.api import full_validation, shacl_violations
from vartari.kernel.gate import Kernel
from vartari.kernel.tbox import AS
from vartari.ontology import TBOX_NAME
from vartari.store.chain import Verdict

MODEL = "claude-opus-5-5"
PROPOSAL_TEXT = "Next task: write the acceptance tests of the kernel. Shall I start?"
AFFIRMATIVE_TEXT = "Go"
QUALIFIED_TEXT = "ok, but change the task to the bootstrap of the kernel"
CONFIRMATION_WORDS = "yes, that is the next task"
USER_CHANNEL = str(OM.userChannel)
MODEL_CHANNEL = str(OM.modelChannel)
PROPOSAL = SourceRecord(
    "3c1f2a4e-6b7d-4e8f-9a0b-1c2d3e4f5a61",
    "2026-11-08T01:00:01.000Z",
    assistant_message("msg_proposal", {"type": "text", "text": PROPOSAL_TEXT}, "end_turn"),
)
STOP_HOOK_SUMMARY = SourceRecord(
    "4d2e3b5f-7c8e-4f90-8b1c-2d3e4f5a6b72",
    "2026-11-08T01:00:01.500Z",
    {"type": "system", "subtype": "stop_hook_summary", "hookCount": 1},
)
UNITS = PREFIXES + "PREFIX prov: <http://www.w3.org/ns/prov#> SELECT ?unit WHERE { ?unit a om:DiscourseUnit . }"
ANNOTATION = """@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
<{record}> a om:DiscourseAnnotation ;
    om:annotates <{reply}> ;
    om:dialogueAct [ a om:{function} ] ;
    om:dimension om:taskDimension ;
    om:functionalDependence <{antecedent}> ;
    om:channel om:modelChannel ;
    om:contentAddress "sha256:0000000000000000000000000000000000000000000000000000000000000000" ;
    om:ingestionTime "2026-11-08T10:00:02+09:00"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "{model}" ] .
"""


def reply_record(text: str) -> SourceRecord:
    return SourceRecord("5e3f4c6a-8d9f-4a01-9c2d-3e4f5a6b7c83", "2026-11-08T01:00:02.000Z", typed_message(text))


def transcript(directory: Path, reply_text: str) -> Path:
    records = (PROPOSAL, STOP_HOOK_SUMMARY, reply_record(reply_text))
    parents = (None, PROPOSAL.uuid, STOP_HOOK_SUMMARY.uuid)
    lines = [
        json.dumps(
            {
                "parentUuid": parent,
                "isSidechain": False,
                "sessionId": SESSION_ID,
                "uuid": record.uuid,
                "timestamp": record.timestamp,
                **record.body,
            },
            ensure_ascii=False,
        )
        + "\n"
        for record, parent in zip(records, parents, strict=True)
    ]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{SESSION_ID}.jsonl"
    path.write_text("".join(lines), encoding="utf-8")
    return path


def ingested_units(
    capsys: pytest.CaptureFixture[str], kernel: Kernel, store: Path, repository: Path, source: Path
) -> dict[str, dict]:
    counter = KernelCounter(kernel)
    argv = ["checkpoint", "--label", LABEL, "--source", str(source), "--store", str(store)]
    code, compiled = run(capsys, argv, counter.opener(), repository)
    assert code == 0, compiled
    code, answered_units = run(capsys, ["query", UNITS, "--store", str(store)], counter.opener(), repository)
    assert code == 0, answered_units
    return {row["text"]: row for row in answered_units["units"]}


def annotation(reply: str, antecedent: str, function: str) -> str:
    return ANNOTATION.format(record=new_iri(), reply=reply, antecedent=antecedent, function=function, model=MODEL)


def reply_outcome(
    capsys: pytest.CaptureFixture[str],
    kernel: Kernel,
    root: Path,
    repository: Path,
    reply_text: str,
    function: str | None,
) -> dict:
    store_dir = root / "store"
    units = ingested_units(capsys, kernel, store_dir, repository, transcript(root / "transcripts", reply_text))
    proposal = units[PROPOSAL_TEXT]["unit"]
    reply = units[reply_text]["unit"]
    with api.open_store(store_dir, kernel) as store:
        reading = None
        if function is not None:
            reading = api.propose_turtle(kernel, store, annotation(reply, proposal, function))
        task = new_iri()
        first = new_iri()
        written_first = propose(
            kernel,
            store,
            batch(typing(task, [FIXTURE.Task]), task_status(first, [proposal], task, FIXTURE.potentialStatus)),
        )
        second = new_iri()
        written_second = propose(
            kernel, store, task_status(second, [reply], task, FIXTURE.potentialStatus, previous=first)
        )
        rows = api.query_answers(kernel, store, TASK_STATUSES).rows
        view = api.accepted_view(store)
    return {
        "proposal": proposal,
        "reply": reply,
        "reply_row": units[reply_text],
        "reading": reading,
        "first": written_first,
        "second": written_second,
        "second_iri": second,
        "rows": rows,
        "view": view,
    }


def assert_written(outcome: dict) -> None:
    if outcome["reading"] is not None:
        assert outcome["reading"].verdict is Verdict.ACCEPTED, outcome["reading"].to_json()
    assert outcome["first"].verdict is Verdict.ACCEPTED, outcome["first"].to_json()
    assert outcome["second"].verdict is Verdict.ACCEPTED, outcome["second"].to_json()


def assert_typed_reply_bound_to_the_proposal(outcome: dict) -> None:
    reply = URIRef(outcome["reply"])
    view = outcome["view"]
    assert set(view.objects(reply, OM.form)) == {OM.typedForm}
    assert set(view.objects(reply, AS.inReplyTo)) == {URIRef(outcome["proposal"])}
    assert set(view.objects(reply, OM.respondsTo)) == set()
    assert outcome["reply_row"].get("respondsTo") is None, outcome["reply_row"]


def test_should_derive_the_user_channel_for_a_version_from_a_typed_reply_read_as_accepting_the_model_suggestion(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = reply_outcome(capsys, kernel, tmp_path, repository, AFFIRMATIVE_TEXT, "AcceptSuggestion")
    assert_typed_reply_bound_to_the_proposal(outcome)
    assert_written(outcome)
    assert answered(outcome["rows"]) == {outcome["second_iri"]: (frozenset({outcome["reply"]}), USER_CHANNEL)}


@pytest.mark.parametrize(
    ("reply_text", "function"),
    [
        pytest.param(AFFIRMATIVE_TEXT, None, id="typed-reply-without-an-annotation"),
        pytest.param(QUALIFIED_TEXT, "Instruct", id="qualified-reply-read-as-a-non-affirmative-function"),
    ],
)
def test_should_keep_the_model_channel_for_a_version_from_a_typed_reply_without_an_affirmative_reading(
    tmp_path: Path,
    repository: Path,
    kernel: Kernel,
    capsys: pytest.CaptureFixture[str],
    reply_text: str,
    function: str | None,
) -> None:
    outcome = reply_outcome(capsys, kernel, tmp_path, repository, reply_text, function)
    assert_typed_reply_bound_to_the_proposal(outcome)
    assert_written(outcome)
    assert answered(outcome["rows"]) == {outcome["second_iri"]: (frozenset({outcome["reply"]}), MODEL_CHANNEL)}


def authorization_violations(kernel: Kernel, view, act: str) -> list[dict]:
    probe = view + kernel.tbox
    probe.add((URIRef(new_iri()), OM.authorizedBy, URIRef(act)))
    _, report = full_validation(probe, kernel.shapes, inplace=True)
    return [
        {"check": violation.check, "focus": violation.focus, "detail": violation.detail}
        for violation in shacl_violations(report, kernel.shapes)
        if violation.focus == act
    ]


def test_should_count_only_a_confirmation_act_as_an_authorization_after_an_affirmative_typed_reply(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = reply_outcome(capsys, kernel, tmp_path, repository, AFFIRMATIVE_TEXT, "AcceptSuggestion")
    assert_written(outcome)
    with api.open_store(tmp_path / "store", kernel) as store:
        [act] = api.propose_text(
            kernel, store, CONFIRMATION_WORDS, "user", repository, SESSION_ID, responds_to=outcome["proposal"]
        ).records
        view = api.accepted_view(store)
    assert authorization_violations(kernel, view, outcome["reply"]), "a typed reply authorized an action"
    assert authorization_violations(kernel, view, act) == []


def test_should_declare_accept_suggestion_as_a_class_outside_the_information_providing_functions(
    fixture_ontology: Path,
) -> None:
    graph = rdflib.Graph().parse(fixture_ontology / TBOX_NAME, format="turtle")
    assert (OM.AcceptSuggestion, RDF.type, OWL.Class) in graph
    assert OM.Inform not in set(graph.transitive_objects(OM.AcceptSuggestion, RDFS.subClassOf))
