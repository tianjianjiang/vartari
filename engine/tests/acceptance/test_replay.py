import contextlib
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from vartari import api, cli, ingest, replay
from vartari.adapters import claude_code
from vartari.checkpoint import resume
from vartari.journal import staged_entries
from vartari.kernel.gate import Kernel
from vartari.kernel.hermit_client import HermitServerError
from vartari.store.states import RecordState
from vartari.store.store import Store, StoreLockedError, local_now

ENGINE_DIR = Path(__file__).resolve().parents[2]
FIXTURE = ENGINE_DIR / "tests/fixtures/claude_code/going_forward_session.jsonl"
LABEL = "durable_replay"
SESSION = "durable-replay-test"
FIRST_BODY = "## Completed\n\n- durable replay, first checkpoint\n"
SECOND_BODY = "## Completed\n\n- durable replay, second checkpoint\n"
OTHER_BODY = "## Completed\n\n- another plan\n"
MARKER_DEADLINE_S = 600.0
MARKER_POLL_S = 0.2
FAST_RETRY = replay.RetryPolicy(interval_s=0.05, backoff_rate=2.0, max_attempts=4)
KernelOpener = Callable[[], AbstractContextManager[Kernel]]


def first_user_unit() -> str:
    source = claude_code.read(FIXTURE)
    unit = next(unit for unit in source.units if unit.channel == "user")
    return ingest.unit_iri(source, unit)


def annotation_turtle(unit: str) -> str:
    return f"""@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
<urn:uuid:{uuid.uuid4()}> a om:DiscourseAnnotation ;
    om:annotates <{unit}> ;
    om:dialogueAct [ a om:Inform ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;
    om:contentAddress "sha256:{"0" * 64}" ;
    om:ingestionTime "{local_now()}"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "fixture" ; om:promptVersion "fixture" ] .
"""


DANGLING = (
    "@prefix om: <https://w3id.org/vartari/ontology#> .\n"
    "<urn:uuid:0b0b0b0b-0000-4000-8000-000000000001> a om:DiscourseAnnotation ;\n"
    "    om:annotates <urn:uuid:0b0b0b0b-0000-4000-8000-00000000dead> .\n"
)


def written(folder: Path, name: str, text: str) -> str:
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return name


def ingest_step() -> dict[str, str]:
    return {"ingest": str(FIXTURE), "sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), "label": LABEL}


def plan_file(folder: Path, steps: list[dict[str, str]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "plan.json"
    path.write_text(json.dumps({"steps": steps}, indent=2), encoding="utf-8")
    return path


def five_step_plan(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    unit = first_user_unit()
    return plan_file(
        folder,
        [
            ingest_step(),
            {"stage": written(folder, "a.ttl", annotation_turtle(unit))},
            {"compile": written(folder, "first.md", FIRST_BODY), "label": LABEL, "session": SESSION},
            {"stage": written(folder, "b.ttl", annotation_turtle(unit))},
            {"compile": written(folder, "second.md", SECOND_BODY), "label": LABEL, "session": SESSION},
        ],
    )


def rejected_plan(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return plan_file(
        folder,
        [
            ingest_step(),
            {"stage": written(folder, "dangling.ttl", DANGLING)},
            {"compile": written(folder, "first.md", FIRST_BODY), "label": LABEL, "session": SESSION},
        ],
    )


def shared(kernel: Kernel) -> KernelOpener:
    @contextlib.contextmanager
    def opened() -> Iterator[Kernel]:
        yield kernel

    return opened


def run_cli(capsys: pytest.CaptureFixture[str], argv: list[str], kernel: Kernel, cwd: Path) -> tuple[int, dict]:
    with contextlib.chdir(cwd):
        code = cli.main(argv, open_kernel=shared(kernel))
    return code, json.loads(capsys.readouterr().out)


def chain_length(store: Path) -> int:
    with api.open_store(store) as opened:
        return len(opened.entries())


def step_states(result: dict) -> list[str]:
    return [step["state"] for step in result["steps"]]


def assert_store_sound(kernel: Kernel, store: Path, checkpoints: int) -> None:
    with api.open_store(store, kernel) as opened:
        assert opened.verify().ok
        assert api.validate(kernel, opened).conforms
        found = resume(kernel, opened, store, LABEL)
        assert len(found["checkpoints"]) == checkpoints
        assert sorted(checkpoint["text"] for checkpoint in found["checkpoints"]) == sorted(
            [FIRST_BODY, SECOND_BODY][:checkpoints]
        )
        assert found["journal"] == []
        assert found["held"] == []


def child_env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(ENGINE_DIR)}


def wait_for(marker: Path, child: subprocess.Popen[str]) -> int:
    deadline = time.monotonic() + MARKER_DEADLINE_S
    while not marker.exists():
        assert child.poll() is None, child.communicate()
        assert time.monotonic() < deadline, "the child never reached the pause point"
        time.sleep(MARKER_POLL_S)
    return int(marker.read_text(encoding="utf-8"))


def killed_at(plan: Path, store: Path, repository: Path, point: str, step: int, marker: Path) -> int:
    argv = [sys.executable, "-m", "tests.acceptance.replay_child", str(plan), str(store), point, str(step), str(marker)]
    child = subprocess.Popen(argv, cwd=repository, env=child_env(), text=True, stdout=subprocess.PIPE)
    try:
        pid = wait_for(marker, child)
        os.kill(child.pid, signal.SIGKILL)
        child.wait()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert child.returncode == -signal.SIGKILL
    return pid


def cli_replay(plan: Path, store: Path, repository: Path) -> tuple[int, dict]:
    argv = [sys.executable, "-m", "vartari.cli", "replay", str(plan), "--store", str(store)]
    completed = subprocess.run(argv, cwd=repository, env=child_env(), text=True, capture_output=True, check=False)
    return completed.returncode, json.loads(completed.stdout)


@pytest.mark.parametrize(("point", "kill_step"), [("after_step", 3), ("after_write", 3)])
def test_should_resume_at_the_first_unfinished_step_after_a_sigkill(
    tmp_path: Path, repository: Path, kernel: Kernel, point: str, kill_step: int
) -> None:
    plan = five_step_plan(tmp_path / "plan")
    store = tmp_path / "store"
    first_pid = killed_at(plan, store, repository, point, kill_step, tmp_path / "paused")
    pending = replay.status(store)["workflows"]
    assert [workflow["status"] for workflow in pending] == ["PENDING"]
    code, result = cli_replay(plan, store, repository)
    assert code == 0, result
    assert result["status"] == "SUCCESS"
    assert step_states(result) == ["succeeded"] * 5
    pids = [step["executor_pid"] for step in result["steps"]]
    finished_before_kill = kill_step if point == "after_step" else kill_step - 1
    assert pids[:finished_before_kill] == [first_pid] * finished_before_kill
    assert first_pid not in pids[finished_before_kill:]
    skipped = [step["skipped"] for step in result["steps"][finished_before_kill:]]
    expected_skips = [False] * (5 - finished_before_kill) if point == "after_step" else [True, False, False]
    assert skipped == expected_skips
    assert all(len(step["attempts"]) == 1 for step in result["steps"])
    assert_store_sound(kernel, store, checkpoints=2)


def test_should_finish_and_report_an_interrupted_plan_before_another_plan_starts(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    store = tmp_path / "store"
    killed_at(five_step_plan(tmp_path / "killed"), store, repository, "after_step", 1, tmp_path / "paused")
    [interrupted] = replay.status(store)["workflows"]
    assert interrupted["status"] == "PENDING"
    folder = tmp_path / "other"
    folder.mkdir()
    step = {"compile": written(folder, "other.md", OTHER_BODY), "label": "other_plan", "session": SESSION}
    plan = plan_file(folder, [step])
    code, result = cli_replay(plan, store, repository)
    listed = {workflow["workflow"]: workflow for workflow in replay.status(store)["workflows"]}
    assert [workflow["status"] for workflow in listed.values()] == ["SUCCESS", "SUCCESS"]
    assert code == 0, result
    assert step_states(result) == ["succeeded"]
    [recovered] = result["recovered"]
    assert recovered == listed[interrupted["workflow"]]
    assert step_states(recovered) == ["succeeded"] * 5
    assert recovered["steps"][-1]["attempts"][-1]["completed_at"] <= result["created_at"]
    assert_store_sound(kernel, store, checkpoints=2)
    code, again = cli_replay(plan, store, repository)
    assert code == 0, again
    assert again["recovered"] == []


def test_should_run_the_plan_and_report_the_reasons_when_the_interrupted_plan_is_rejected(
    tmp_path: Path, repository: Path
) -> None:
    store = tmp_path / "store"
    killed_at(rejected_plan(tmp_path / "killed"), store, repository, "after_step", 1, tmp_path / "paused")
    folder = tmp_path / "other"
    folder.mkdir()
    plan = plan_file(folder, [{"stage": written(folder, "a.ttl", annotation_turtle(first_user_unit()))}])
    code, result = cli_replay(plan, store, repository)
    assert code == 0, result
    assert step_states(result) == ["succeeded"]
    [recovered] = result["recovered"]
    assert recovered["status"] == "ERROR"
    assert step_states(recovered) == ["succeeded", "succeeded", "failed"]
    assert recovered["error"]["type"] == "RejectedStepError"


def test_should_retry_a_transient_failure_with_growing_waits_and_then_succeed(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    plan = five_step_plan(tmp_path / "plan")
    store = tmp_path / "store"
    refusals = {"left": 2}

    @contextlib.contextmanager
    def locked_twice(path: Path, opened_kernel: Kernel | None = None) -> Iterator[Store]:
        if refusals["left"] > 0 and replay.current_step() == 3:
            refusals["left"] -= 1
            raise StoreLockedError(f"{path} is already open for writing by another store")
        with api.open_store(path, opened_kernel) as opened:
            yield opened

    result = replay.run(plan, store, repository, shared(kernel), policy=FAST_RETRY, open_store=locked_twice)
    assert result["status"] == "SUCCESS", result
    third = result["steps"][2]
    assert [attempt["state"] for attempt in third["attempts"]] == ["retried", "retried", "succeeded"]
    assert all("is already open for writing" in attempt["error"] for attempt in third["attempts"][:2])
    first_wait, second_wait = third["waits_s"]
    assert first_wait >= FAST_RETRY.interval_s * 0.9
    assert 1.5 <= second_wait / first_wait <= 2.5
    assert [len(step["attempts"]) for step in result["steps"]] == [1, 1, 3, 1, 1]
    assert_store_sound(kernel, store, checkpoints=2)


def test_should_end_failed_with_the_reasons_when_the_gate_rejects_and_not_retry_on_a_rerun(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = rejected_plan(tmp_path / "plan")
    store = tmp_path / "store"
    code, result = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 1, result
    assert result["status"] == "ERROR"
    assert step_states(result) == ["succeeded", "succeeded", "failed"]
    assert len(result["steps"][2]["attempts"]) == 1
    assert result["error"]["type"] == "RejectedStepError"
    assert any("0b0b0b0b-0000-4000-8000-000000000001" in reason for reason in result["error"]["reasons"])
    length = chain_length(store)
    code, again = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 1, again
    assert again["workflow"] == result["workflow"]
    assert again["error"] == result["error"]
    assert len(again["steps"][2]["attempts"]) == 1
    assert chain_length(store) == length


def cut_transcript_step(folder: Path) -> tuple[dict[str, str], dict[str, object]]:
    folder.mkdir(parents=True, exist_ok=True)
    record = {
        "type": "user",
        "origin": {"kind": "human"},
        "promptSource": "typed",
        "sessionId": SESSION,
        "uuid": "u-cut",
        "timestamp": "2026-12-26T09:00:00+09:00",
        "message": {"role": "user", "content": "cut \ud83d"},
    }
    path = folder / "cut.jsonl"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    source = claude_code.read(path)
    [unit] = source.units
    step = {"ingest": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "label": LABEL}
    return step, {"position": "u-cut", "record": ingest.unit_iri(source, unit), "code_points": 1}


def test_should_report_the_replaced_surrogates_of_an_ingest_step_also_when_it_is_skipped(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    step, listed = cut_transcript_step(tmp_path / "plan")
    store = tmp_path / "store"
    plan = plan_file(tmp_path / "plan", [step, step])
    code, result = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 0, result
    assert [(done["skipped"], done["replaced"]) for done in result["steps"]] == [(False, [listed]), (True, [listed])]


def test_should_name_the_replaced_surrogates_among_the_reasons_of_a_rejected_ingest_step(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    step, _ = cut_transcript_step(tmp_path / "plan")
    store = tmp_path / "store"
    dangling = tmp_path / "plan" / written(tmp_path / "plan", "dangling.ttl", DANGLING)
    run_cli(capsys, ["note", str(dangling), "--store", str(store)], kernel, repository)
    plan = plan_file(tmp_path / "plan", [step])
    code, result = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 1, result
    assert result["error"]["type"] == "RejectedStepError"
    assert "u-cut: unpaired surrogate code points replaced by U+FFFD: 1" in result["error"]["reasons"]


def test_should_retry_a_timed_out_ingest_step_and_name_the_replaced_surrogates_in_each_attempt(
    tmp_path: Path,
    repository: Path,
    kernel: Kernel,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step, _ = cut_transcript_step(tmp_path / "plan")
    store = tmp_path / "store"
    run_cli(capsys, ["note", "--text", "waits", "--channel", "user", "--store", str(store)], kernel, repository)
    monkeypatch.setattr(replay, "DEFAULT_COMPILE_LIMIT_S", 1e-6)
    plan = plan_file(tmp_path / "plan", [step])
    result = replay.run(plan, store, repository, shared(kernel), policy=FAST_RETRY)
    assert result["error"]["type"] == "DBOSMaxStepRetriesExceeded"
    attempts = result["steps"][0]["attempts"]
    assert len(attempts) == FAST_RETRY.max_attempts
    named = "u-cut: unpaired surrogate code points replaced by U+FFFD: 1"
    assert all(named in attempt["error"] for attempt in attempts[:-1])


def test_should_keep_every_line_break_of_a_compiled_body(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "plan"
    folder.mkdir()
    (folder / "body.md").write_bytes(b"first\r\nsecond\rthird\n")
    plan = plan_file(folder, [{"compile": "body.md", "label": LABEL, "session": SESSION}])
    store = tmp_path / "store"
    code, result = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 0, result
    with api.open_store(store) as opened:
        assert api.unit_text(opened, result["steps"][0]["checkpoint"]) == "first\r\nsecond\rthird\n"


@pytest.mark.parametrize(
    ("failure", "error_type", "attempts"),
    [
        (StoreLockedError("the store is already open for writing by another store"), "DBOSMaxStepRetriesExceeded", 4),
        (HermitServerError("server closed its output"), "HermitServerError", 1),
    ],
)
def test_should_run_the_plan_again_when_its_last_run_failed_without_a_gate_rejection(
    tmp_path: Path, repository: Path, kernel: Kernel, failure: Exception, error_type: str, attempts: int
) -> None:
    plan = five_step_plan(tmp_path / "plan")
    store = tmp_path / "store"

    @contextlib.contextmanager
    def failing_at_the_third_step(path: Path, opened_kernel: Kernel | None = None) -> Iterator[Store]:
        if replay.current_step() == 3:
            raise failure
        with api.open_store(path, opened_kernel) as opened:
            yield opened

    failed = replay.run(
        plan, store, repository, shared(kernel), policy=FAST_RETRY, open_store=failing_at_the_third_step
    )
    assert failed["status"] == "ERROR", failed
    assert failed["error"]["type"] == error_type
    assert len(failed["steps"][2]["attempts"]) == attempts
    again = replay.run(plan, store, repository, shared(kernel), policy=FAST_RETRY)
    assert again["status"] == "SUCCESS", again
    assert again["workflow"] == f"{failed['workflow']}-retry-1"
    assert_store_sound(kernel, store, checkpoints=2)
    third = replay.run(plan, store, repository, shared(kernel), policy=FAST_RETRY)
    assert third["workflow"] == again["workflow"]
    assert [workflow["status"] for workflow in replay.status(store)["workflows"]] == ["ERROR", "SUCCESS"]


def test_should_write_nothing_when_a_succeeded_plan_runs_again(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = five_step_plan(tmp_path / "plan")
    store = tmp_path / "store"
    code, first = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 0, first
    assert [step["skipped"] for step in first["steps"]] == [False] * 5
    length = chain_length(store)
    journal = staged_entries(store)
    code, again = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 0, again
    assert again["steps"] == first["steps"]
    assert chain_length(store) == length
    assert staged_entries(store) == journal
    shutil.move(store / replay.DURABLE_DIR, tmp_path / "durable-set-aside")
    code, fresh = run_cli(capsys, ["replay", str(plan), "--store", str(store)], kernel, repository)
    assert code == 0, fresh
    assert [step["skipped"] for step in fresh["steps"]] == [True] * 5
    assert chain_length(store) == length
    with api.open_store(store, kernel) as opened:
        unit = first_user_unit()
        assert opened.state(unit).state is RecordState.ACCEPTED
    assert_store_sound(kernel, store, checkpoints=2)


def test_should_list_each_workflow_with_its_step_states(
    tmp_path: Path, repository: Path, kernel: Kernel, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    code, failed = run_cli(
        capsys, ["replay", str(rejected_plan(tmp_path / "r")), "--store", str(store)], kernel, repository
    )
    assert code == 1
    code, listed = run_cli(capsys, ["replay", "--status", "--store", str(store)], kernel, repository)
    assert code == 0
    [workflow] = listed["workflows"]
    assert workflow["workflow"] == failed["workflow"]
    assert workflow["status"] == "ERROR"
    assert step_states(workflow) == ["succeeded", "succeeded", "failed"]


def test_should_create_a_private_durable_folder_when_replay_runs_first(tmp_path: Path, repository: Path) -> None:
    folder = tmp_path / "plan"
    folder.mkdir()
    plan = plan_file(folder, [{"stage": written(folder, "a.ttl", DANGLING)}])
    store = tmp_path / "new" / "store"
    store.parent.mkdir()
    previous = os.umask(0o022)
    try:
        cli_replay(plan, store, repository)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(store.stat().st_mode) == 0o700
    assert stat.S_IMODE((store / replay.DURABLE_DIR).stat().st_mode) == 0o700
