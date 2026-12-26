import contextlib
import dataclasses
import json
import subprocess
from pathlib import Path

import pytest
import rdflib

from tests.acceptance.test_mechanical_ingestion import (
    SDK,
    SESSION_ID,
    SOURCE,
    SUGGESTION,
    UNLISTED,
    typed_message,
    write_transcript,
)
from vartari import cli, ingest
from vartari.adapters import SourceUnit, claude_code
from vartari.api import open_store
from vartari.kernel.shacl_warm import full_validation, load_shapes
from vartari.ontology import tbox_graph
from vartari.store.chain import EventKind

NOW = "2026-11-06T09:00:00+09:00"


class InjectedFailure(RuntimeError):
    pass


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path.resolve()


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "source", SOURCE)


def run_ingest(capsys: pytest.CaptureFixture[str], store: Path, repository: Path, source: Path) -> tuple[int, dict]:
    with contextlib.chdir(repository):
        code = cli.main(["checkpoint", "--label", "ingest", "--source", str(source), "--store", str(store)])
    payload = json.loads(capsys.readouterr().out)
    return code, payload.get("ingested", payload)


def entry_count(store: Path) -> int:
    with open_store(store) as opened:
        return len(opened.entries())


def test_should_refuse_a_transcript_with_a_malformed_complete_line_and_write_nothing(
    tmp_path: Path, repository: Path, transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    with transcript.open("a", encoding="utf-8") as appended:
        appended.write("{not json\n")
    code, refused = run_ingest(capsys, store, repository, transcript)
    assert code == cli.EXIT_REFUSED, refused
    assert "not a JSON record" in refused["error"]
    assert entry_count(store) == 0


CUT_TEXTS = {
    "u-high": ("cut \ud83d", "cut \ufffd", 1),
    "u-low": ("\ude00 rest", "\ufffd rest", 1),
    "u-pair": ("whole \U0001f600 pair", "whole \U0001f600 pair", 0),
    "u-two": ("a \ud83d b \ude00 c", "a \ufffd b \ufffd c", 2),
    "u-none": ("逐字 plain", "逐字 plain", 0),
}


def test_should_replace_each_unpaired_surrogate_of_a_transcript_and_list_its_record(
    tmp_path: Path, repository: Path, transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    with transcript.open("a", encoding="utf-8") as appended:
        for uuid, (text, _, _) in CUT_TEXTS.items():
            record = {"sessionId": SESSION_ID, "uuid": uuid, "timestamp": NOW, **typed_message(text)}
            appended.write(json.dumps(record) + "\n")
    source = claude_code.read(transcript)
    iris = {unit.position: ingest.unit_iri(source, unit) for unit in source.units}
    code, ingested = run_ingest(capsys, store, repository, transcript)
    assert code == cli.EXIT_OK, ingested
    with open_store(store) as opened:
        stored = {
            uuid: opened.content(opened.record_entry(iris[uuid]).content_sha256).decode("utf-8") for uuid in CUT_TEXTS
        }
    assert {uuid: [ord(point) for point in text] for uuid, text in stored.items()} == {
        uuid: [ord(point) for point in expected] for uuid, (_, expected, _) in CUT_TEXTS.items()
    }
    listed = [
        {"position": uuid, "record": iris[uuid], "code_points": replaced}
        for uuid, (_, _, replaced) in CUT_TEXTS.items()
        if replaced
    ]
    assert ingested["replaced"] == listed
    code, again = run_ingest(capsys, store, repository, transcript)
    assert code == cli.EXIT_OK, again
    assert (again["staged"], again["replaced"]) == ([], listed)


def test_should_list_no_replacement_when_no_text_holds_an_unpaired_surrogate(
    tmp_path: Path, repository: Path, transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, ingested = run_ingest(capsys, tmp_path / "store", repository, transcript)
    assert code == cli.EXIT_OK, ingested
    assert "replaced" not in ingested


def test_should_report_the_records_no_listed_class_covers_as_unclassified(
    tmp_path: Path, repository: Path, transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, ingested = run_ingest(capsys, tmp_path / "store", repository, transcript)
    assert code == cli.EXIT_OK, ingested
    assert ingested["unclassified"] == [SDK.uuid, UNLISTED.uuid]


def test_should_write_nothing_when_the_ingest_fails_midway_and_everything_when_it_is_run_again(
    tmp_path: Path, repository: Path, transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    appended = ingest.append_copy
    calls: list[str] = []

    def failing_after_five(opened, record_iri: str, text: bytes, description: bytes | None, at: str) -> None:
        if len(calls) == 5:
            raise InjectedFailure(record_iri)
        calls.append(record_iri)
        appended(opened, record_iri, text, description, at)

    monkeypatch.setattr(ingest, "append_copy", failing_after_five)
    with open_store(store) as opened, pytest.raises(InjectedFailure):
        ingest.write_source(opened, claude_code.read(transcript), repository)
    assert entry_count(store) == 0
    monkeypatch.setattr(ingest, "append_copy", appended)
    with open_store(store) as opened:
        written = ingest.write_source(opened, claude_code.read(transcript), repository)
        units = [entry.record_iri for entry in opened.entries() if entry.kind is EventKind.LAYER1_UNIT]
    assert list(written.staged) == units
    assert len(units) == len(claude_code.read(transcript).units)


def described_units(transcript: Path, repository: Path) -> list[tuple[SourceUnit, bytes | None]]:
    source = claude_code.read(transcript)
    return [(unit, ingest.description(source, unit, repository, NOW)) for unit in source.units]


def every_template(transcript: Path, repository: Path) -> list[tuple[SourceUnit, bytes | None]]:
    source = claude_code.read(transcript)
    variants = [variant for unit in source.units for variant in {unit, dataclasses.replace(unit, activity=None)}]
    return [(unit, ingest.description(source, unit, repository, NOW)) for unit in variants]


def test_should_describe_every_ingested_channel_and_form_within_the_shapes(transcript: Path, repository: Path) -> None:
    shapes = load_shapes()
    tbox = tbox_graph()
    described = [(unit, body) for unit, body in every_template(transcript, repository) if body is not None]
    source = claude_code.read(transcript)
    by_position = {unit.position: unit for unit in source.units}
    found = {}
    for unit, body in described:
        graph = rdflib.Graph().parse(data=body.decode("utf-8"), format="nt")
        if unit.replies_to is not None:
            target = ingest.description(source, by_position[unit.replies_to], repository, NOW)
            assert target is not None
            graph.parse(data=target.decode("utf-8"), format="nt")
        graph += tbox
        conforms, report = full_validation(graph, shapes, inplace=True)
        found[(unit.position, unit.activity)] = conforms or report.serialize(format="turtle")
    covered = {(unit.channel, unit.form, unit.activity is not None) for unit, _ in described}
    assert covered == {
        ("user", None, False),
        ("model", None, True),
        ("model", None, False),
        ("tool", None, True),
        ("tool", None, False),
    }
    assert found == {(unit.position, unit.activity): True for unit, _ in described}


def test_should_copy_a_confirmation_act_without_a_target_and_not_describe_it(
    transcript: Path, repository: Path
) -> None:
    undescribed = [unit for unit, body in described_units(transcript, repository) if body is None]
    assert [(unit.position, unit.form) for unit in undescribed] == [(SUGGESTION.uuid, claude_code.CONFIRMATION_ACT)]
