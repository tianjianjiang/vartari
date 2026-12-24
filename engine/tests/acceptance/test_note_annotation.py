from pathlib import Path

import pytest
from rdflib import RDF, Literal, URIRef

from tests.acceptance.support import OM
from tests.acceptance.test_accepted_view_integrity import accepted_view
from tests.acceptance.test_checkpoint import KernelCounter, note_text, run
from vartari.api import open_store
from vartari.kernel.gate import Kernel

USER_TURN = "fix the root cause not the symptom!"
BODY = "## Completed\n- [x] annotation staged by act\n"
LABEL = "ontology_memory_project_scope"
MODEL = "claude-opus-5-5"
CONFIDENCE_WITHOUT_PROMPT_VERSION = """@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix obo: <http://purl.obolibrary.org/obo/> .
<{record}> a om:DiscourseAnnotation ;
    om:annotates <{unit}> ;
    om:dialogueAct [ a om:Instruct ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;
    obo:SEPIO_0000168 0.8 ;
    om:contentAddress "sha256:0000000000000000000000000000000000000000000000000000000000000000" ;
    om:ingestionTime "2026-11-04T20:00:00+09:00"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "{model}" ] .
"""


@pytest.fixture
def counter(kernel: Kernel) -> KernelCounter:
    return KernelCounter(kernel)


def checkpoint(capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path) -> dict:
    body = store.parent / "body.md"
    body.write_text(BODY, encoding="utf-8")
    argv = ["checkpoint", "--label", LABEL, "--body", str(body), "--session", "s-1", "--store", str(store)]
    return run(capsys, argv, counter.opener(), repository)[1]


def test_note_act_stages_one_annotation_per_act_without_a_prompt_version(
    tmp_path: Path, repository: Path, counter: KernelCounter, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    unit = note_text(capsys, counter, store, repository, USER_TURN, "user")
    argv = ["note", "--annotates", unit, "--act", "Inform", "--act", "Instruct", "--model", MODEL]
    code, staged = run(capsys, [*argv, "--store", str(store)], counter.opener(), repository)
    assert code == 0, staged
    assert len(staged["staged"]) == 2
    compiled = checkpoint(capsys, counter, store, repository)
    assert compiled["validate"]["conforms"] is True, compiled
    assert compiled["journal"] == []
    with open_store(store, kernel) as opened:
        view = accepted_view(opened, kernel)
    annotations = set(view.subjects(OM.annotates, URIRef(unit)))
    assert {str(annotation) for annotation in annotations} == set(staged["staged"])
    acts = {
        kind
        for annotation in annotations
        for act in view.objects(annotation, OM.dialogueAct)
        for kind in view.objects(act, RDF.type)
    }
    assert {OM.Inform, OM.Instruct} <= acts
    assert set(view.objects(None, OM.promptVersion)) == set()
    assert Literal(MODEL) in set(view.objects(None, OM.modelName))


@pytest.mark.parametrize(
    "extra",
    [["--text", "words", "--channel", "user"], ["--act", "Instruct"], ["--annotates", "not an iri", "--act", "Inform"]],
    ids=["act-with-text", "act-without-annotates", "annotates-not-an-iri"],
)
def test_note_act_refuses_an_incomplete_or_mixed_request_and_stages_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    store = tmp_path / "store"
    argv = ["note", *extra, "--model", MODEL, "--store", str(store)]
    if "--annotates" not in extra:
        argv = ["note", "--act", "Inform", *extra, "--model", MODEL, "--store", str(store)]
    code, refused = run(capsys, argv, counter.opener(), repository)
    assert code == 2
    assert "error" in refused
    code, resumed = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert resumed["journal"] == []


def test_checkpoint_rejects_a_confidence_value_without_a_prompt_version(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    unit = note_text(capsys, counter, store, repository, USER_TURN, "user")
    record = "urn:uuid:5d0c2f0e-6a43-4a56-9d55-1c1f1e0b7a01"
    block = tmp_path / "confidence.ttl"
    block.write_text(CONFIDENCE_WITHOUT_PROMPT_VERSION.format(record=record, unit=unit, model=MODEL), encoding="utf-8")
    code, staged = run(capsys, ["note", str(block), "--store", str(store)], counter.opener(), repository)
    assert code == 0, staged
    compiled = checkpoint(capsys, counter, store, repository)
    rejected = [entry for entry in compiled["blocks"] if record in entry["records"]]
    assert [entry["verdict"] for entry in rejected] != ["accepted"], compiled
    assert [entry["iri"] for entry in compiled["journal"]] == [staged["block"]]
