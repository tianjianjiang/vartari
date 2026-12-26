import contextlib
import io
import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from tests.acceptance.support import dialogue_act, function_class, new_iri, turtle
from vartari import cli
from vartari.api import open_store, unit_text
from vartari.checkpoint import VALIDATION_RECORD, engine_sha256, resume, write_checkpoint
from vartari.kernel.gate import Kernel
from vartari.ontology import tbox_graph
from vartari.read import READ_CACHE
from vartari.store.states import RecordState

KernelOpener = Callable[[], AbstractContextManager[Kernel]]
USER_TURN = "use a turn-level compile unit; checkpoint is when to compile"
MODEL_PROPOSAL = "proposal: compile staged notes at the checkpoint"
CONFIRMATION = "yes"
CHECKPOINT_BODY = "## Completed\n- [x] checkpoint command\n\n## Next\nmeasure the compile time\n"
SECOND_BODY = "## Completed\n- [x] resume command\n"
LABEL = "ontology_memory_project_scope"


class KernelCounter:
    def __init__(self, kernel: Kernel) -> None:
        self.kernel = kernel
        self.opened = 0
        self.batches = 0

    def opener(self) -> KernelOpener:
        @contextlib.contextmanager
        def opened() -> Iterator[Kernel]:
            self.opened += 1
            original = self.kernel.propose_batch

            def counted(store, candidates):  # type: ignore[no-untyped-def]
                self.batches += 1
                return original(store, candidates)

            self.kernel.propose_batch = counted  # type: ignore[method-assign]
            try:
                yield self.kernel
            finally:
                del self.kernel.propose_batch

        return opened


def run(capsys: pytest.CaptureFixture[str], argv: list[str], opener: KernelOpener, cwd: Path) -> tuple[int, dict]:
    with contextlib.chdir(cwd):
        code = cli.main(argv, open_kernel=opener)
    return code, json.loads(capsys.readouterr().out)


def note_text(
    capsys: pytest.CaptureFixture[str],
    counter: KernelCounter,
    store: Path,
    repository: Path,
    text: str,
    channel: str,
    *extra: str,
) -> str:
    code, staged = run(
        capsys,
        ["note", "--text", text, "--channel", channel, "--session", "s-1", "--store", str(store), *extra],
        counter.opener(),
        repository,
    )
    assert code == 0, staged
    [iri] = staged["staged"]
    return iri


def chain_length(store: Path) -> int:
    with open_store(store) as opened:
        return len(opened.entries())


@pytest.fixture
def counter(kernel: Kernel) -> KernelCounter:
    return KernelCounter(kernel)


def test_note_stages_a_turn_without_the_kernel_or_the_ledger(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    assert counter.opened == 0
    assert not (store / "ledger.db").exists() or chain_length(store) == 0


def test_note_stages_every_turtle_record_after_a_comment_that_ends_in_a_carriage_return(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    records = [f"urn:uuid:0b0b0b0b-0000-4000-8000-00000000000{number}" for number in (1, 2)]
    acts = [turtle(dialogue_act(record, new_iri(), function_class(tbox_graph(), "Inform"))) for record in records]
    data = f"{acts[0]}\n# a comment\r{acts[1]}".replace("\n", "\r").encode()
    block = tmp_path / "acts.ttl"
    block.write_bytes(data)
    code, staged = run(capsys, ["note", str(block), "--store", str(tmp_path / "store")], counter.opener(), repository)
    assert code == 0, staged
    assert sorted(staged["staged"]) == records


def test_note_and_checkpoint_body_replace_each_unpaired_surrogate_and_report_it(
    tmp_path: Path,
    repository: Path,
    counter: KernelCounter,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = tmp_path / "store"
    note = ["note", "--text", "a \ud83d b \ude00 \U0001f600", "--channel", "user", "--session", "s-1"]
    code, noted = run(capsys, [*note, "--store", str(store)], counter.opener(), repository)
    assert code == 0, noted
    [unit] = noted["staged"]
    assert noted["replaced"] == [{"record": unit, "code_points": 2}]
    monkeypatch.setattr("sys.stdin", io.StringIO("body \ud83d \U0001f600"))
    saved = ["checkpoint", "--label", LABEL, "--body", "-", "--session", "s-1", "--store", str(store)]
    code, compiled = run(capsys, saved, counter.opener(), repository)
    assert code == 0, compiled
    assert compiled["replaced"] == [{"record": compiled["checkpoint"], "code_points": 1}]
    with open_store(store) as opened:
        assert unit_text(opened, unit) == "a \ufffd b \ufffd \U0001f600"
        assert unit_text(opened, compiled["checkpoint"]) == "body \ufffd \U0001f600"


@pytest.mark.parametrize("from_standard_input", [False, True])
def test_checkpoint_body_keeps_every_line_break_of_its_source(
    tmp_path: Path,
    repository: Path,
    counter: KernelCounter,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    from_standard_input: bool,
) -> None:
    store = tmp_path / "store"
    text = "first\r\nsecond\rthird\n"
    body = tmp_path / "body.md"
    body.write_bytes(text.encode("utf-8"))
    monkeypatch.setattr("sys.stdin", io.StringIO(text, newline=""))
    source = "-" if from_standard_input else str(body)
    saved = ["checkpoint", "--label", LABEL, "--body", source, "--session", "s-1", "--store", str(store)]
    code, compiled = run(capsys, saved, counter.opener(), repository)
    assert code == 0, compiled
    with open_store(store) as opened:
        assert unit_text(opened, compiled["checkpoint"]) == text


def test_checkpoint_reports_the_replaced_surrogates_of_a_body_that_timed_out(
    tmp_path: Path,
    repository: Path,
    counter: KernelCounter,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = tmp_path / "store"
    monkeypatch.setattr("sys.stdin", io.StringIO("body \ud83d"))
    saved = ["checkpoint", "--label", LABEL, "--body", "-", "--time-limit", "0.000001", "--store", str(store)]
    code, compiled = run(capsys, saved, counter.opener(), repository)
    assert code == 1, compiled
    assert compiled["checkpoint"] is None
    [held] = compiled["checkpoint_block"]["records"]
    assert compiled["replaced"] == [{"record": held, "code_points": 1}]


def test_note_refuses_turtle_that_does_not_parse_and_stages_nothing(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    broken = tmp_path / "broken.ttl"
    broken.write_text("<urn:uuid:x> a <urn:y", encoding="utf-8")
    code, refused = run(capsys, ["note", str(broken), "--store", str(store)], counter.opener(), repository)
    assert code == 2
    assert "error" in refused
    code, resumed = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert resumed["journal"] == []


def test_checkpoint_compiles_staged_turns_in_one_batch_and_resume_reads_it_back(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    proposal = note_text(capsys, counter, store, repository, MODEL_PROPOSAL, "model")
    act = note_text(capsys, counter, store, repository, CONFIRMATION, "user", "--responds-to", proposal)
    body = tmp_path / "body.md"
    body.write_text(CHECKPOINT_BODY, encoding="utf-8")
    code, compiled = run(
        capsys,
        ["checkpoint", "--label", LABEL, "--body", str(body), "--session", "s-1", "--store", str(store)],
        counter.opener(),
        repository,
    )
    assert code == 0, compiled
    assert counter.batches == 2
    [block] = compiled["blocks"]
    assert block["verdict"] == "accepted"
    assert set(block["records"]) == {user, proposal, act}
    assert compiled["verify"]["ok"] is True
    assert compiled["validate"]["conforms"] is True
    assert compiled["journal"] == []
    with open_store(store) as opened:
        assert {opened.state(iri).state.value for iri in (user, proposal, act, compiled["checkpoint"])} == {"accepted"}
    code, resumed = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0
    assert [entry["text"] for entry in resumed["checkpoints"]] == [CHECKPOINT_BODY]
    assert resumed["checkpoints"][0]["unit"] == compiled["checkpoint"]


def test_a_noted_turn_keeps_its_note_time_as_observation_time(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    code, resumed = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    [staged] = resumed["journal"]
    noted_at = staged["observed_at"]
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, compiled
    sparql = (
        "PREFIX om: <https://w3id.org/vartari/ontology#> "
        "PREFIX xsd: <http://www.w3.org/2001/XMLSchema#> "
        f'SELECT ?unit WHERE {{ ?unit om:observationTime "{noted_at}"^^xsd:dateTime . }}'
    )
    code, answered = run(capsys, ["query", sparql, "--store", str(store)], counter.opener(), repository)
    assert [row["unit"] for row in answered["units"]] == [user]


def test_an_annotation_on_a_staged_turn_compiles_after_the_turn(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    annotation = tmp_path / "act.ttl"
    annotation.write_text(
        turtle(dialogue_act(new_iri(), user, function_class(tbox_graph(), "Instruct"))), encoding="utf-8"
    )
    code, staged = run(capsys, ["note", str(annotation), "--store", str(store)], counter.opener(), repository)
    assert code == 0, staged
    assert counter.opened == 0
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, compiled
    assert [block["verdict"] for block in compiled["blocks"]] == ["accepted", "accepted"]
    assert compiled["journal"] == []


def test_a_rejected_block_stays_staged_and_the_other_blocks_still_compile(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    dangling = tmp_path / "dangling.ttl"
    dangling.write_text(
        "@prefix om: <https://w3id.org/vartari/ontology#> .\n"
        "<urn:uuid:0b0b0b0b-0000-4000-8000-000000000001> a om:DiscourseAnnotation ;\n"
        "    om:annotates <urn:uuid:0b0b0b0b-0000-4000-8000-00000000dead> .\n",
        encoding="utf-8",
    )
    code, staged = run(capsys, ["note", str(dangling), "--store", str(store)], counter.opener(), repository)
    assert code == 0, staged
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 1
    verdicts = {block["verdict"] for block in compiled["blocks"]}
    assert verdicts == {"accepted", "rejected"}
    with open_store(store) as opened:
        assert opened.state(user).state.value == "accepted"
    assert [entry["kind"] for entry in compiled["journal"]] == ["turtle"]
    assert compiled["journal"][0]["reasons"]


def test_a_timed_out_body_reports_its_reason_and_is_held_for_reingestion(
    tmp_path: Path, repository: Path, impatient_kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with open_store(root, impatient_kernel) as store:
        written = write_checkpoint(impatient_kernel, store, LABEL, CHECKPOINT_BODY, repository, "s-timeout")
        assert written.verdict == "timeout", written.to_json()
        assert written.reasons == (f"timeout after {impatient_kernel.time_limit_s} s",), written.to_json()
        [body] = written.records
        assert store.state(body).state is RecordState.HELD_FOR_REINGESTION
        assert body in resume(impatient_kernel, store, root, LABEL)["held"]


def test_checkpoints_under_one_label_accumulate_newest_first(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    for text in (CHECKPOINT_BODY, SECOND_BODY):
        body = tmp_path / "body.md"
        body.write_text(text, encoding="utf-8")
        code, compiled = run(
            capsys,
            ["checkpoint", "--label", LABEL, "--body", str(body), "--store", str(store)],
            counter.opener(),
            repository,
        )
        assert code == 0, compiled
    run(
        capsys,
        ["checkpoint", "--label", "other_label", "--body", str(body), "--store", str(store)],
        counter.opener(),
        repository,
    )
    code, resumed = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert [entry["text"] for entry in resumed["checkpoints"]] == [SECOND_BODY, CHECKPOINT_BODY]


def test_a_crash_after_commit_does_not_compile_a_turn_twice(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    note_text(capsys, counter, store, repository, USER_TURN, "user")
    journal = store / "journal"
    [entry] = list(journal.iterdir())
    kept = entry.read_bytes()
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, compiled
    entry.write_bytes(kept)
    before = chain_length(store)
    code, again = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, again
    assert again["blocks"] == []
    assert again["journal"] == []
    assert chain_length(store) == before


def test_a_reingested_turn_keeps_the_original_observation_time(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    original = "2026-11-02T17:54:32+09:00"
    user = note_text(capsys, counter, store, repository, USER_TURN, "user", "--observed-at", original)
    code, compiled = run(capsys, ["checkpoint", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, compiled
    sparql = (
        "PREFIX om: <https://w3id.org/vartari/ontology#> "
        "PREFIX xsd: <http://www.w3.org/2001/XMLSchema#> "
        f'SELECT ?unit WHERE {{ ?unit om:observationTime "{original}"^^xsd:dateTime . }}'
    )
    code, answered = run(capsys, ["query", sparql, "--store", str(store)], counter.opener(), repository)
    assert [row["unit"] for row in answered["units"]] == [user]


@pytest.mark.parametrize(
    "observed_at",
    ["2026-11-02T17:54:32", "2026-11-02T17:54:32+09:00:30", "2026-11-02T17:54:32+14:01", "2026-11-02T17:54:32-14:01"],
    ids=["without a zone", "zone offset with seconds", "zone offset above 14 hours", "zone offset below -14 hours"],
)
def test_note_refuses_an_observation_time_whose_zone_the_ontology_cannot_hold(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str], observed_at: str
) -> None:
    store = tmp_path / "store"
    code, refused = run(
        capsys,
        [
            "note",
            "--text",
            USER_TURN,
            "--channel",
            "user",
            "--observed-at",
            observed_at,
            "--store",
            str(store),
        ],
        counter.opener(),
        repository,
    )
    assert code == 2, refused
    assert "error" in refused
    assert not (store / "journal").exists()


def checkpoint_with(
    capsys: pytest.CaptureFixture[str], counter: KernelCounter, store: Path, repository: Path, text: str
) -> dict:
    body = store.parent / "body.md"
    body.write_text(text, encoding="utf-8")
    code, compiled = run(
        capsys,
        ["checkpoint", "--label", LABEL, "--body", str(body), "--store", str(store)],
        counter.opener(),
        repository,
    )
    assert code == 0, compiled
    return compiled


def test_a_read_after_a_new_checkpoint_sees_the_new_records_through_the_compiled_view(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with(capsys, counter, store, repository, CHECKPOINT_BODY)
    assert (store / READ_CACHE).is_file()
    code, first = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, first
    assert len(first["checkpoints"]) == 1
    checkpoint_with(capsys, counter, store, repository, SECOND_BODY)
    code, second = run(capsys, ["resume", "--label", LABEL, "--store", str(store)], counter.opener(), repository)
    assert code == 0, second
    assert [entry["text"] for entry in second["checkpoints"]] == [SECOND_BODY, CHECKPOINT_BODY]


def test_answers_from_the_compiled_view_equal_answers_entailed_afresh(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    user = note_text(capsys, counter, store, repository, USER_TURN, "user")
    annotation = tmp_path / "act.ttl"
    annotation.write_text(
        turtle(dialogue_act(new_iri(), user, function_class(tbox_graph(), "Instruct"))), encoding="utf-8"
    )
    run(capsys, ["note", str(annotation), "--store", str(store)], counter.opener(), repository)
    checkpoint_with(capsys, counter, store, repository, CHECKPOINT_BODY)
    sparql = (
        "PREFIX om: <https://w3id.org/vartari/ontology#> "
        "SELECT ?annotation WHERE { ?annotation om:dialogueAct ?act . ?act a om:Instruct . }"
    )
    code, cached = run(capsys, ["query", sparql, "--store", str(store)], counter.opener(), repository)
    assert code == 0, cached
    (store / READ_CACHE).unlink()
    code, fresh = run(capsys, ["query", sparql, "--store", str(store)], counter.opener(), repository)
    assert code == 0, fresh
    assert cached == fresh
    assert len(fresh["annotations"]) == 1


def test_the_whole_view_is_validated_again_only_when_the_ontology_changes(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    first = checkpoint_with(capsys, counter, store, repository, CHECKPOINT_BODY)
    second = checkpoint_with(capsys, counter, store, repository, SECOND_BODY)
    assert first["validate"]["mode"] == "full"
    assert first["validate"]["conforms"] is True
    assert second["validate"]["mode"] == "incremental"
    record = json.loads((store / VALIDATION_RECORD).read_text(encoding="utf-8"))
    record["ontology_sha256"] = "0" * 64
    (store / VALIDATION_RECORD).write_text(json.dumps(record), encoding="utf-8")
    third = checkpoint_with(capsys, counter, store, repository, SECOND_BODY)
    assert third["validate"]["mode"] == "full"


def test_the_whole_view_is_validated_again_when_the_engine_code_changes(
    tmp_path: Path, repository: Path, counter: KernelCounter, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    checkpoint_with(capsys, counter, store, repository, CHECKPOINT_BODY)
    record = json.loads((store / VALIDATION_RECORD).read_text(encoding="utf-8"))
    assert record["engine_sha256"] == engine_sha256()
    record["engine_sha256"] = "0" * 64
    (store / VALIDATION_RECORD).write_text(json.dumps(record), encoding="utf-8")
    again = checkpoint_with(capsys, counter, store, repository, SECOND_BODY)
    assert again["validate"]["mode"] == "full"
