import contextlib
import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from tests.acceptance.support import dialogue_act, function_class, new_iri, turtle
from vartari import cli
from vartari.api import open_store
from vartari.checkpoint import VALIDATION_RECORD, engine_sha256
from vartari.kernel.gate import Kernel
from vartari.ontology import tbox_graph
from vartari.read import READ_CACHE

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
