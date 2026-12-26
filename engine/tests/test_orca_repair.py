import contextlib
import dataclasses
import hashlib
import inspect
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
import rdflib
from rdflib import RDF, BNode, Literal
from rdflib.namespace import PROV

from tools.orca_journal_snapshot import take_snapshot
from vartari import cli, ingest, orca_repair
from vartari.adapters import SnapshotUse, SourceError, SourceUnit, claude_code
from vartari.api import open_store, unit_text
from vartari.kernel.shacl_warm import full_validation, load_shapes
from vartari.kernel.tbox import OM
from vartari.ontology import tbox_graph

SESSION = "0e5a1c2d-0000-4000-8000-000000000001"
MAIL_PREFIX = "──── From: worker-1"
TIME = "2026-12-01T10:00:00.000Z"


def prompt(uuid: str, text: str, **fields: object) -> dict[str, object]:
    return {
        "type": "user",
        "sessionId": SESSION,
        "uuid": uuid,
        "parentUuid": None,
        "timestamp": TIME,
        "promptSource": "sdk",
        "entrypoint": "orca",
        "cwd": "/synthetic/work",
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        **fields,
    }


def queued(uuid: str, source_uuid: str, text: str | list[dict[str, str]]) -> dict[str, object]:
    return {
        "type": "attachment",
        "sessionId": SESSION,
        "uuid": uuid,
        "parentUuid": None,
        "timestamp": "2026-12-01T10:05:00.000Z",
        "entrypoint": "orca",
        "attachment": {
            "type": "queued_command",
            "prompt": text,
            "commandMode": "prompt",
            "source_uuid": source_uuid,
            "timestamp": "2026-12-01T10:04:59.500Z",
        },
    }


RECORDS = [
    prompt("a-typed", "synthetic typed prompt one"),
    prompt("a-absent-kind", "synthetic typed prompt two"),
    prompt("b-mail", f"{MAIL_PREFIX}\nsynthetic mail body"),
    prompt("c-client-prefix", f"{MAIL_PREFIX}\nsynthetic pasted mail"),
    prompt("d-host-user", "synthetic agent send text"),
    prompt("d-host-absent", "synthetic host text"),
    prompt("e-no-row-prefix", f"{MAIL_PREFIX}\nsynthetic unjournaled mail"),
    prompt("f-no-row", "synthetic unjournaled prompt"),
    prompt("conflict", "synthetic conflicting rows"),
    prompt("human-origin", "synthetic stamped prompt", origin={"kind": "human"}),
    queued("q-typed", "q-typed-source", "synthetic queued prompt"),
    queued("q-mail", "q-mail-source", f"{MAIL_PREFIX}\nsynthetic queued mail"),
    prompt("a-device", "synthetic prompt typed on a paired device"),
    prompt("g-launch", "synthetic launch prompt"),
    prompt("g-agent", "synthetic prompt an agent sent as a client"),
]

JOURNAL = [
    ("m-1", "a-typed", "client", "user", "host"),
    ("m-2", "a-absent-kind", "client", None, "host"),
    ("m-3", "b-mail", "host", "agent", None),
    ("m-4", "c-client-prefix", "client", "user", "host"),
    ("m-5", "d-host-user", "host", "user", None),
    ("m-6", "d-host-absent", "host", None, "host"),
    ("m-7", "conflict", "client", "user", "host"),
    ("m-8", "conflict", "host", "agent", None),
    ("m-9", "q-typed-source", "client", "user", "host"),
    ("m-10", "q-mail-source", "host", "agent", None),
    ("m-11", "a-device", "client", "user", "device"),
    ("m-12", "g-launch", "client", "user", None),
    ("m-13", "g-agent", "client", "user", "agent"),
    ("m-14", "not-in-transcript", "client", "user", "host"),
]

EXPECTED_CASES = {
    "a-typed": "a",
    "a-absent-kind": "a",
    "b-mail": "b",
    "c-client-prefix": "c",
    "d-host-user": "d",
    "d-host-absent": "d",
    "e-no-row-prefix": "e",
    "f-no-row": "f",
    "conflict": "conflict",
    "q-typed": "a",
    "q-mail": "b",
    "a-device": "a",
    "g-launch": "g",
    "g-agent": "g",
}


def write_transcript(directory: Path, records: list[dict[str, object]]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{SESSION}.jsonl"
    path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records), encoding="utf-8")
    return path


def write_journal(path: Path, rows: list[tuple[str, str, str, str | None, str | None]], session: str = SESSION) -> Path:
    connection = sqlite3.connect(path)
    connection.execute(
        "create table journal_submission_attempts (message_id text not null, current integer not null, "
        "admission_body_json text, payload_json text not null)"
    )
    for message_id, record_uuid, origin, kind, typed_by in rows:
        payload: dict[str, object] = {
            "origin": origin,
            "providerItemId": f"claude:{session}:{record_uuid}",
            "clientMessageId": "x",
        }
        if kind is not None:
            payload["source"] = {"kind": kind}
        admission: dict[str, object] = {"blocks": [{"type": "text", "text": "synthetic journal text"}]}
        if typed_by is not None:
            admission["typedBy"] = {"by": typed_by}
        connection.execute(
            "insert into journal_submission_attempts values (?, 1, ?, ?)",
            (message_id, json.dumps(admission), json.dumps(payload)),
        )
    connection.execute(
        "insert into journal_submission_attempts values (?, 0, null, ?)",
        ("m-stale", json.dumps({"origin": "client", "providerItemId": f"claude:{session}:f-no-row"})),
    )
    connection.commit()
    connection.close()
    return path


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "projects", RECORDS)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return write_journal(tmp_path / "agent-session-domain.db", JOURNAL)


@pytest.fixture
def snapshot(tmp_path: Path, transcript: Path, database: Path) -> Path:
    path = tmp_path / "evidence" / "snapshot.json"
    take_snapshot(transcript, database, path)
    return path


def test_should_classify_every_candidate_record_by_rule_one(transcript: Path, snapshot: Path) -> None:
    repaired = orca_repair.repair(transcript, snapshot)
    assert repaired.cases == EXPECTED_CASES


def test_should_produce_a_user_unit_only_for_case_a(transcript: Path, snapshot: Path) -> None:
    repaired = orca_repair.repair(transcript, snapshot)
    units = {unit.position: unit for unit in repaired.source.units}
    assert set(units) == {"a-typed", "a-absent-kind", "q-typed", "a-device"}
    assert {unit.channel for unit in units.values()} == {"user"}
    assert units["a-typed"].text == "synthetic typed prompt one"
    assert units["q-typed"].text == "synthetic queued prompt"
    assert units["q-typed"].observed_at == "2026-12-01T10:04:59.500Z"


REMINDER = "<system-reminder>synthetic reminder</system-reminder>"
MAIL = f"{MAIL_PREFIX}\nsynthetic mail body"


def text_blocks(*texts: str) -> list[dict[str, str]]:
    return [{"type": "text", "text": text} for text in texts]


@pytest.mark.parametrize(
    "content",
    [
        text_blocks(REMINDER, MAIL),
        text_blocks(REMINDER, f"\n{MAIL}"),
        text_blocks("\n", MAIL),
        f"\n{MAIL}",
        f"{REMINDER}\n{MAIL}",
    ],
)
@pytest.mark.parametrize("queue", [False, True])
def test_should_make_no_user_unit_of_mail_behind_white_space_or_a_block_of_the_harness(
    tmp_path: Path, content: str | list[dict[str, str]], queue: bool
) -> None:
    record = (
        queued("mail", "mail-source", content)
        if queue
        else prompt("mail", "", message={"role": "user", "content": content})
    )
    transcript = write_transcript(tmp_path / "projects", [record])
    row = ("m-1", "mail-source" if queue else "mail", "client", "user", "host")
    database = write_journal(tmp_path / "journal.db", [row])
    taken = tmp_path / "snapshot.json"
    take_snapshot(transcript, database, taken)
    repaired = orca_repair.repair(transcript, taken)
    assert repaired.source.units == ()
    assert repaired.source.unclassified == ("mail",)


def repaired_from(tmp_path: Path, *typed_by: str | None) -> orca_repair.Repair:
    transcript = write_transcript(tmp_path / "projects", [prompt("sent", "synthetic prompt")])
    rows = [(f"m-{number}", "sent", "client", "user", value) for number, value in enumerate(typed_by)]
    taken = tmp_path / "snapshot.json"
    take_snapshot(transcript, write_journal(tmp_path / "journal.db", rows), taken)
    return orca_repair.repair(transcript, taken)


def test_should_make_no_user_unit_of_a_launch_prompt_orca_does_not_mark_as_typed(tmp_path: Path) -> None:
    repaired = repaired_from(tmp_path, None)
    assert repaired.source.units == ()
    assert repaired.cases == {"sent": "g"}
    assert repaired.source.unclassified == ("sent",)


@pytest.mark.parametrize("typed_by", ["host", "device"])
def test_should_make_a_user_unit_of_a_prompt_typed_at_the_host_or_on_a_device(tmp_path: Path, typed_by: str) -> None:
    repaired = repaired_from(tmp_path, typed_by)
    assert [unit.text for unit in repaired.source.units] == ["synthetic prompt"]
    assert repaired.cases == {"sent": "a"}
    assert repaired.source.unclassified == ()


@pytest.mark.parametrize("typed_by", ["agent", "a value Orca adds later"])
def test_should_make_no_user_unit_of_a_prompt_any_other_sender_typed(tmp_path: Path, typed_by: str) -> None:
    repaired = repaired_from(tmp_path, typed_by)
    assert repaired.source.units == ()
    assert repaired.cases == {"sent": "g"}
    assert repaired.source.unclassified == ("sent",)


@pytest.mark.parametrize("typed_by", [("host", None), (None, "host")])
def test_should_make_no_user_unit_when_only_one_of_two_rows_is_marked_as_typed(
    tmp_path: Path, typed_by: tuple[str | None, str | None]
) -> None:
    repaired = repaired_from(tmp_path, *typed_by)
    assert repaired.source.units == ()
    assert repaired.cases == {"sent": "g"}


def test_should_refuse_a_snapshot_the_old_tool_took_without_the_typed_by_key(
    tmp_path: Path, transcript: Path, snapshot: Path
) -> None:
    taken = json.loads(snapshot.read_text(encoding="utf-8"))
    for row in taken["rows"]:
        del row["typed_by"]
    old = tmp_path / "old.json"
    old.write_text(json.dumps(taken), encoding="utf-8")
    with pytest.raises(SourceError, match="typed_by.*Take a new snapshot"):
        orca_repair.repair(transcript, old)


def test_should_list_cases_c_d_f_g_and_conflicting_rows_as_unclassified(transcript: Path, snapshot: Path) -> None:
    repaired = orca_repair.repair(transcript, snapshot)
    assert set(repaired.source.unclassified) == {
        "c-client-prefix",
        "d-host-user",
        "d-host-absent",
        "f-no-row",
        "conflict",
        "g-launch",
        "g-agent",
    }


def test_should_give_the_repaired_source_the_system_kind_and_hash_the_adapter_gives(
    transcript: Path, snapshot: Path
) -> None:
    repaired = orca_repair.repair(transcript, snapshot)
    adapter = claude_code.read(transcript)
    assert repaired.source.content_hash == adapter.content_hash
    assert (repaired.source.source_system, repaired.source.container_kind) == (
        adapter.source_system,
        adapter.container_kind,
    )


def test_should_leave_the_adapter_reporting_the_sdk_prompts_as_unclassified(transcript: Path) -> None:
    adapter = claude_code.read(transcript)
    assert "a-typed" in adapter.unclassified
    assert all(unit.position != "a-typed" for unit in adapter.units)


def test_should_classify_from_the_snapshot_without_the_database(
    tmp_path: Path, transcript: Path, database: Path, snapshot: Path
) -> None:
    database.rename(tmp_path / "moved.db")
    repaired = orca_repair.repair(transcript, snapshot)
    assert repaired.cases == EXPECTED_CASES


def test_should_offer_no_way_to_open_the_orca_database() -> None:
    assert not hasattr(orca_repair, "take_snapshot")
    assert not hasattr(orca_repair, "repair_with_snapshot")
    assert list(inspect.signature(orca_repair.repair_in_scope).parameters) == ["transcript", "snapshot_path"]


def test_should_refuse_a_snapshot_taken_against_other_transcript_bytes(transcript: Path, snapshot: Path) -> None:
    with transcript.open("a", encoding="utf-8") as appended:
        appended.write(json.dumps(prompt("later", "synthetic later prompt")) + "\n")
    with pytest.raises(SourceError, match="snapshot"):
        orca_repair.repair(transcript, snapshot)


def snapshot_sha256(snapshot: Path) -> str:
    return f"sha256:{hashlib.sha256(snapshot.read_bytes()).hexdigest()}"


def test_should_name_the_snapshot_and_journal_facts_used_by_a_repaired_unit(transcript: Path, snapshot: Path) -> None:
    repaired = orca_repair.repair(transcript, snapshot)
    units = {unit.position: unit for unit in repaired.source.units}
    transcript_hash = claude_code.read(transcript).content_hash
    assert units["a-typed"].snapshot == SnapshotUse(snapshot_sha256(snapshot), transcript_hash, "m-1", "client", "user")
    assert units["a-absent-kind"].snapshot == SnapshotUse(
        snapshot_sha256(snapshot), transcript_hash, "m-2", "client", None
    )


def test_should_carry_no_environment_assumption_field() -> None:
    assert "environment" not in {field.name for field in dataclasses.fields(SourceUnit)}


def repaired_graph(tmp_path: Path, transcript: Path, snapshot: Path, position: str) -> rdflib.Graph:
    repaired = orca_repair.repair(transcript, snapshot)
    unit = next(unit for unit in repaired.source.units if unit.position == position)
    body = ingest.description(repaired.source, unit, tmp_path, "2026-12-17T09:00:00+09:00")
    assert body is not None
    return rdflib.Graph().parse(data=body.decode("utf-8"), format="nt")


def conforms(graph: rdflib.Graph) -> tuple[bool, str]:
    graph += tbox_graph()
    found, report = full_validation(graph, load_shapes(), inplace=True)
    return found, report.serialize(format="turtle")


def test_should_describe_the_ingestion_of_a_repaired_unit_as_using_one_snapshot_entity(
    tmp_path: Path, transcript: Path, snapshot: Path
) -> None:
    graph = repaired_graph(tmp_path, transcript, snapshot, "a-typed")
    ingestions = list(graph.subjects(RDF.type, OM.Ingestion))
    assert len(ingestions) == 1
    used = list(graph.objects(ingestions[0], PROV.used))
    assert len(used) == 1
    entity = used[0]
    assert (entity, RDF.type, PROV.Entity) in graph
    assert graph.value(entity, OM.contentAddress) == Literal(snapshot_sha256(snapshot))
    assert graph.value(entity, OM.containerContentHash) == Literal(claude_code.read(transcript).content_hash)
    assert graph.value(entity, OM.sourceMessageId) == Literal("m-1")
    assert graph.value(entity, OM.submissionOrigin) == Literal("client")
    assert graph.value(entity, OM.submissionSourceKind) == Literal("user")
    assert list(graph.objects(None, OM.hasAssumption)) == []


@pytest.mark.parametrize("position", ["a-typed", "a-absent-kind", "q-typed"])
def test_should_describe_a_repaired_unit_within_the_shapes(
    tmp_path: Path, transcript: Path, snapshot: Path, position: str
) -> None:
    found, report = conforms(repaired_graph(tmp_path, transcript, snapshot, position))
    assert found, report


def entity_of(graph: rdflib.Graph) -> rdflib.term.Node:
    return next(graph.objects(None, PROV.used))


def drop(graph: rdflib.Graph, predicate: rdflib.URIRef) -> rdflib.Graph:
    graph.remove((entity_of(graph), predicate, None))
    return graph


def second_entity(graph: rdflib.Graph) -> rdflib.Graph:
    ingestion = next(graph.subjects(PROV.used, None))
    extra = BNode()
    for _, predicate, value in list(graph.triples((entity_of(graph), None, None))):
        graph.add((extra, predicate, value))
    graph.add((ingestion, PROV.used, extra))
    return graph


def doubled(graph: rdflib.Graph, predicate: rdflib.URIRef, value: str) -> rdflib.Graph:
    graph.add((entity_of(graph), predicate, Literal(value)))
    return graph


def foreign(graph: rdflib.Graph) -> rdflib.Graph:
    graph.add((entity_of(graph), OM.channel, OM.userChannel))
    return graph


def malformed_hash(graph: rdflib.Graph) -> rdflib.Graph:
    entity = entity_of(graph)
    graph.set((entity, OM.contentAddress, Literal("sha256:short")))
    return graph


@pytest.mark.parametrize(
    "broken",
    [
        lambda graph: drop(graph, OM.contentAddress),
        lambda graph: drop(graph, OM.containerContentHash),
        lambda graph: drop(graph, OM.sourceMessageId),
        lambda graph: drop(graph, OM.submissionOrigin),
        lambda graph: doubled(graph, OM.submissionOrigin, "host"),
        lambda graph: doubled(graph, OM.submissionSourceKind, "agent"),
        second_entity,
        foreign,
        malformed_hash,
    ],
    ids=[
        "no-snapshot-hash",
        "no-transcript-hash",
        "no-message-id",
        "no-origin",
        "two-origins",
        "two-source-kinds",
        "two-snapshot-entities",
        "unlisted-property",
        "malformed-hash",
    ],
)
def test_should_reject_a_repaired_ingestion_that_breaks_the_snapshot_shape(
    tmp_path: Path, transcript: Path, snapshot: Path, broken
) -> None:
    found, _ = conforms(broken(repaired_graph(tmp_path, transcript, snapshot, "a-typed")))
    assert not found


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path.resolve()


def run_repair(
    capsys: pytest.CaptureFixture[str], store: Path, repository: Path, transcript: Path, snapshot: Path
) -> tuple[int, dict]:
    with contextlib.chdir(repository):
        code = cli.main(
            [
                "repair-orca-prompts",
                "--source",
                str(transcript),
                "--snapshot",
                str(snapshot),
                "--store",
                str(store),
            ]
        )
    return code, json.loads(capsys.readouterr().out)


def entry_count(store: Path) -> int:
    with open_store(store) as opened:
        return len(opened.entries())


def test_should_replace_an_unpaired_surrogate_of_a_repaired_prompt_and_list_its_record(
    tmp_path: Path, repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    transcript = tmp_path / f"{SESSION}.jsonl"
    transcript.write_text(json.dumps(prompt("sent", "cut \ud83d")) + "\n", encoding="utf-8")
    taken = tmp_path / "snapshot.json"
    take_snapshot(
        transcript, write_journal(tmp_path / "journal.db", [("m-1", "sent", "client", "user", "host")]), taken
    )
    store = tmp_path / "store"
    code, repaired = run_repair(capsys, store, repository, transcript, taken)
    assert code == cli.EXIT_OK, repaired
    [record] = repaired["staged"]
    assert repaired["replaced"] == [{"position": "sent", "record": record, "code_points": 1}]
    with open_store(store) as opened:
        assert unit_text(opened, record) == "cut \ufffd"


def test_should_write_the_case_a_units_once_and_nothing_on_a_rerun(
    tmp_path: Path,
    repository: Path,
    transcript: Path,
    database: Path,
    snapshot: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = tmp_path / "store"
    code, first = run_repair(capsys, store, repository, transcript, snapshot)
    assert code == cli.EXIT_OK, first
    assert len(first["staged"]) == 4
    assert first["cases"] == EXPECTED_CASES
    assert first["validation"]["conforms"] is True
    assert first["snapshot"]["sha256"] == f"sha256:{hashlib.sha256(snapshot.read_bytes()).hexdigest()}"
    assert first["transcript_sha256"] == claude_code.read(transcript).content_hash
    count = entry_count(store)
    database.rename(tmp_path / "moved.db")
    code, second = run_repair(capsys, store, repository, transcript, snapshot)
    assert code == cli.EXIT_OK, second
    assert second["staged"] == []
    assert second["cases"] == EXPECTED_CASES
    assert entry_count(store) == count


def run_query(capsys: pytest.CaptureFixture[str], store: Path, repository: Path, sparql: str) -> list[str]:
    with contextlib.chdir(repository):
        code = cli.main(["query", sparql, "--store", str(store)])
    payload = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_OK, payload
    return sorted(row["unit"] for row in payload["units"])


QUERY = (
    "PREFIX om: <https://w3id.org/vartari/ontology#> PREFIX prov: <http://www.w3.org/ns/prov#> "
    "SELECT ?unit WHERE {{ ?unit prov:wasGeneratedBy ?ingestion . ?ingestion prov:used ?snapshot . "
    "?snapshot {predicate} {value} . }}"
)


def test_should_find_the_repaired_units_by_snapshot_hash_and_by_origin_with_a_typed_query(
    tmp_path: Path, repository: Path, transcript: Path, snapshot: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    code, repaired = run_repair(capsys, store, repository, transcript, snapshot)
    assert code == cli.EXIT_OK, repaired
    staged = sorted(repaired["staged"])
    by_hash = QUERY.format(predicate="om:contentAddress", value=json.dumps(snapshot_sha256(snapshot)))
    assert run_query(capsys, store, repository, by_hash) == staged
    by_origin = QUERY.format(predicate="om:submissionOrigin", value='"client"')
    assert run_query(capsys, store, repository, by_origin) == staged
    by_host = QUERY.format(predicate="om:submissionOrigin", value='"host"')
    assert run_query(capsys, store, repository, by_host) == []
    by_message = QUERY.format(predicate="om:sourceMessageId", value='"m-9"')
    assert len(run_query(capsys, store, repository, by_message)) == 1


def test_should_refuse_a_missing_snapshot_and_write_nothing(
    tmp_path: Path, repository: Path, transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    missing = tmp_path / "evidence" / "missing.json"
    code, refused = run_repair(capsys, store, repository, transcript, missing)
    assert code == cli.EXIT_REFUSED, refused
    assert "snapshot" in refused["error"]
    assert not missing.exists()
    assert not store.exists() or entry_count(store) == 0


def test_should_refuse_an_orca_database_option(
    tmp_path: Path, repository: Path, transcript: Path, snapshot: Path, database: Path
) -> None:
    with contextlib.chdir(repository), pytest.raises(SystemExit):
        cli.main(
            [
                "repair-orca-prompts",
                "--source",
                str(transcript),
                "--snapshot",
                str(snapshot),
                "--orca-database",
                str(database),
                "--store",
                str(tmp_path / "store"),
            ]
        )
