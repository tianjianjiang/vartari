import json
from pathlib import Path

import pytest
import rdflib

from tests.acceptance.support import OM
from tests.acceptance.test_checkpoint import KernelCounter, run
from tests.acceptance.test_mechanical_ingestion import LABEL, SOURCE, SUGGESTION, write_transcript
from tests.store.support import TickingClock
from vartari import cli, ingest
from vartari.adapters import claude_code
from vartari.api import STORE_USER_IRI, open_store
from vartari.kernel.gate import Kernel
from vartari.store.chain import EventKind
from vartari.store.states import DerivedState, RecordState
from vartari.store.store import Store

SESSION_ID = "5f0c2a7e-0000-4000-8000-0000000000aa"
TYPED_TEXT = "resume"
HUMAN_QUEUED_TEXT = "stop  and fix the\nfailing test first "
PEER_QUEUED_TEXT = "ts-critique report: the proposal holds"
NOTIFICATION_QUEUED_TEXT = "<task-notification>done</task-notification>"
SIDE_AGENT_QUEUED_TEXT = (
    "Here is a note offered by a side agent:\n\n> Heads up · the plan reuses the same blind evaluation"
)
SUB_MILLISECOND_OBSERVATION = "2026-11-05T10:00:01.250123+09:00"


@pytest.fixture
def counter(kernel: Kernel) -> KernelCounter:
    return KernelCounter(kernel)


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "source", SOURCE)


def checkpoint_with_source(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, cwd: Path, source: Path
) -> tuple[int, dict]:
    return run(
        capsys, ["checkpoint", "--label", LABEL, "--source", str(source), "--store", str(store)], counter.opener(), cwd
    )


def entry_count(store: Path) -> int:
    if not (store / "ledger.db").exists():
        return 0
    with open_store(store) as opened:
        return len(opened.entries())


def typed_record(uuid: str, cwd: str, text: str = TYPED_TEXT) -> dict:
    return {
        "type": "user",
        "uuid": uuid,
        "sessionId": SESSION_ID,
        "timestamp": "2026-11-05T01:00:00.000Z",
        "cwd": cwd,
        "origin": {"kind": "human"},
        "promptSource": "typed",
        "message": {"role": "user", "content": text},
    }


def queued_attachment(uuid: str, prompt: str, origin: str, human_turn: bool) -> dict:
    attachment = {
        "type": "queued_command",
        "prompt": prompt,
        "commandMode": "prompt",
        "origin": {"kind": origin},
        "timestamp": "2026-11-05T01:00:05.250Z",
    }
    if human_turn:
        attachment["humanTurn"] = True
    else:
        attachment["isMeta"] = True
    return {
        "type": "attachment",
        "uuid": uuid,
        "sessionId": SESSION_ID,
        "timestamp": "2026-11-05T01:00:06.000Z",
        "cwd": "/tmp/work",
        "attachment": attachment,
    }


def write_records(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
    return path


def suggestion_iri(transcript: Path) -> str:
    source = claude_code.read(transcript)
    [unit] = [unit for unit in source.units if unit.position == SUGGESTION.uuid]
    return ingest.unit_iri(source, unit)


def described_positions(transcript: Path) -> list[str]:
    return [unit.position for unit in claude_code.read(transcript).units if unit.form is None]


def stated_ingestion_time(store: Store, description_sha256: str) -> str:
    body = store.content(description_sha256)
    assert body is not None
    graph = rdflib.Graph().parse(data=body.decode("utf-8"), format="nt")
    [time] = set(graph.objects(None, OM.ingestionTime))
    return str(time)


def test_should_keep_a_copy_without_a_description_pending_after_ingestion_and_after_a_checkpoint(
    tmp_path: Path, repository: Path, counter: KernelCounter, transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    code, compiled = checkpoint_with_source(capsys, counter, store, repository, transcript)
    assert code == cli.EXIT_OK, compiled
    suggestion = suggestion_iri(transcript)
    assert suggestion in compiled["ingested"]["staged"]
    with open_store(store) as opened:
        assert opened.state(suggestion) == DerivedState(RecordState.PENDING)
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == cli.EXIT_OK, compiled
    with open_store(store) as opened:
        assert opened.state(suggestion) == DerivedState(RecordState.PENDING)


def test_should_give_every_entry_of_one_ingestion_and_its_stated_ingestion_time_one_clock_reading(
    tmp_path: Path, repository: Path, transcript: Path
) -> None:
    with Store.open(tmp_path / "store", STORE_USER_IRI, clock=TickingClock()) as store:
        ingest.write_source(store, claude_code.read(transcript), repository)
        entries = store.entries()
        descriptions = [entry for entry in entries if entry.kind is EventKind.UNIT_DESCRIPTION]
        times = {
            (
                store.record_entry(entry.refs[0]).at,
                entry.at,
                store.state(entry.refs[0]).accepted_at,
                stated_ingestion_time(store, entry.content_sha256),
            )
            for entry in descriptions
        }
    assert len(descriptions) == len(described_positions(transcript))
    assert {entry.at for entry in entries} == {next(iter(times))[0]}
    assert all(len(set(row)) == 1 for row in times)


def test_should_refuse_a_missing_source_and_write_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    code, refused = checkpoint_with_source(capsys, counter, store, repository, tmp_path / "absent.jsonl")
    assert code == cli.EXIT_REFUSED, refused
    assert entry_count(store) == 0


def test_should_report_no_ingestion_when_the_checkpoint_names_no_source(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == cli.EXIT_OK, compiled
    assert compiled["ingested"] is None


def test_should_accept_a_note_whose_observation_time_has_sub_millisecond_digits_and_keep_them_verbatim(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    note = ["note", "--text", "probe", "--channel", "user", "--session", "probe", "--store", str(store)]
    code, staged = run(capsys, [*note, "--observed-at", SUB_MILLISECOND_OBSERVATION], counter.opener(), repository)
    assert code == cli.EXIT_OK, staged
    [unit] = staged["staged"]
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == cli.EXIT_OK, compiled
    with open_store(store) as opened:
        assert opened.state(unit).state is RecordState.ACCEPTED
        bodies = [
            opened.content(entry.content_sha256)
            for entry in opened.entries()
            if entry.kind is EventKind.UNIT_DESCRIPTION and entry.refs == (unit,)
        ]
    assert [SUB_MILLISECOND_OBSERVATION.encode("utf-8") in body for body in bodies] == [True]


def test_should_make_one_verbatim_user_unit_of_a_human_prompt_queued_during_a_turn(tmp_path: Path) -> None:
    source = write_records(
        tmp_path / f"{SESSION_ID}.jsonl",
        [
            typed_record("u-typed", "/tmp/work"),
            queued_attachment("u-queued-human", HUMAN_QUEUED_TEXT, "human", human_turn=True),
            queued_attachment("u-queued-peer", PEER_QUEUED_TEXT, "peer", human_turn=False),
            queued_attachment("u-queued-notification", NOTIFICATION_QUEUED_TEXT, "task-notification", False),
        ],
    )
    units = claude_code.read(source).units
    assert [(unit.position, unit.observed_at, unit.channel, unit.text, unit.form) for unit in units] == [
        ("u-typed", "2026-11-05T01:00:00.000Z", "user", TYPED_TEXT, None),
        ("u-queued-human", "2026-11-05T01:00:05.250Z", "user", HUMAN_QUEUED_TEXT, None),
    ]


def test_should_copy_a_human_message_that_quotes_another_agent_verbatim_as_one_user_unit(
    tmp_path: Path,
) -> None:
    source = claude_code.read(
        write_records(
            tmp_path / f"{SESSION_ID}.jsonl",
            [
                typed_record("u-typed", "/tmp/work"),
                queued_attachment("u-queued-side-agent", SIDE_AGENT_QUEUED_TEXT, "human", human_turn=True),
            ],
        )
    )
    assert [(unit.position, unit.channel, unit.text) for unit in source.units] == [
        ("u-typed", "user", TYPED_TEXT),
        ("u-queued-side-agent", "user", SIDE_AGENT_QUEUED_TEXT),
    ]
    assert source.unclassified == ()


@pytest.mark.parametrize(
    "timestamp", ["not-a-date", "2026-13-45T99:00:00Z", "2026-02-30T01:00:00Z", "2026-11-05 01:00:00Z"]
)
def test_should_refuse_a_transcript_whose_unit_time_is_not_an_xsd_date_time_and_write_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str], timestamp: str
) -> None:
    record = {**typed_record("u-typed", str(repository)), "timestamp": timestamp}
    source = write_records(tmp_path / "source" / f"{SESSION_ID}.jsonl", [record])
    store = tmp_path / "store"
    code, refused = checkpoint_with_source(capsys, counter, store, repository, source)
    assert code == cli.EXIT_REFUSED, refused
    assert "line 1" in refused["error"]
    assert entry_count(store) == 0


@pytest.mark.parametrize("field", ["sessionId", "uuid"])
def test_should_refuse_a_transcript_whose_unit_identifier_is_not_a_string_and_write_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str], field: str
) -> None:
    record = {**typed_record("u-typed", str(repository)), field: 7}
    source = write_records(tmp_path / "source" / f"{SESSION_ID}.jsonl", [record])
    store = tmp_path / "store"
    code, refused = checkpoint_with_source(capsys, counter, store, repository, source)
    assert code == cli.EXIT_REFUSED, refused
    assert "line 1" in refused["error"]
    assert entry_count(store) == 0
