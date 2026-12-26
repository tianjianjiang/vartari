import contextlib
import fcntl
import hashlib
import json
import os
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from dbos import DBOS, DBOSClient, SetWorkflowID, StepInfo, WorkflowHandle, WorkflowStatus

from vartari import journal
from vartari.adapters import transcript
from vartari.api import open_store as open_kernel_store
from vartari.checkpoint import DEFAULT_COMPILE_LIMIT_S, CheckpointResult, checkpoint, note_turtle, resume
from vartari.ingest import Ingested, replacements, unit_iri, write_source
from vartari.kernel.batch import split_records
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.states import RecordState
from vartari.store.store import Store, StoreLockedError, local_now

DURABLE_DIR = "durable"
SYSTEM_DATABASE = "dbos.sqlite"
REPLAY_LOCK = "replay.lock"
LOCK_FILE_MODE = 0o600
APPLICATION = "vartari-replay"
APPLICATION_VERSION = "replay-1"
WORKFLOW_NAME = "vartari.replay"
DBOS_LOG_LEVEL = "ERROR"
SLEEP_STEP = "DBOS.sleep"
INGEST = "ingest"
STAGE = "stage"
COMPILE = "compile"
KINDS = (INGEST, STAGE, COMPILE)
AFTER_WRITE = "after_write"
AFTER_STEP = "after_step"
PENDING = "PENDING"
ENQUEUED = "ENQUEUED"
SUCCESS = "SUCCESS"
ERROR = "ERROR"
SUCCEEDED = "succeeded"
FAILED = "failed"
RETRIED = "retried"
RUNNING = "running"
NOT_STARTED = "pending"
RUNTIME = "runtime"
KEEP_LINE_BREAKS = ""

Pause = Callable[[str, int], None]
KernelOpener = Callable[[], AbstractContextManager[Kernel]]
StoreOpener = Callable[[Path, Kernel], AbstractContextManager[Store]]


class ReplayError(ValueError):
    pass


class StepFailure(Exception):
    def __init__(self, step: int, reasons: Sequence[str]) -> None:
        super().__init__(step, list(reasons))
        self.step = step
        self.reasons = list(reasons)

    def __str__(self) -> str:
        return f"step {self.step}: " + "; ".join(self.reasons)


class TransientStepError(StepFailure):
    pass


class RejectedStepError(StepFailure):
    pass


class BrakeStepError(StepFailure):
    pass


@dataclass(frozen=True)
class RetryPolicy:
    interval_s: float = 1.0
    backoff_rate: float = 2.0
    max_attempts: int = 4


@dataclass
class Runtime:
    store_path: Path
    kernel: Kernel
    open_store: StoreOpener
    pause: Pause
    step: int | None = None


@dataclass(frozen=True)
class Outcome:
    records: int
    checkpoint: str | None = None
    skipped: bool = False
    replaced: tuple[dict[str, object], ...] = ()


ACTIVE: dict[str, Runtime] = {}


def no_pause(point: str, step: int) -> None:
    return None


def active() -> Runtime:
    return ACTIVE[RUNTIME]


def current_step() -> int | None:
    runtime = ACTIVE.get(RUNTIME)
    return None if runtime is None else runtime.step


def durable_dir(store_path: Path) -> Path:
    return store_path / DURABLE_DIR


def system_database_url(store_path: Path) -> str:
    return f"sqlite:///{(durable_dir(store_path) / SYSTEM_DATABASE).absolute()}"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resolved_step(folder: Path, number: int, step: Mapping[str, Any]) -> dict[str, str]:
    kinds = [kind for kind in KINDS if kind in step]
    if len(kinds) != 1:
        raise ReplayError(f"step {number} names {kinds or 'no kind'}; give exactly one of {', '.join(KINDS)}")
    kind = kinds[0]
    path = (folder / str(step[kind])).absolute()
    if not path.is_file():
        raise ReplayError(f"step {number}: no file at {path}")
    found = file_sha256(path)
    if kind == INGEST and step.get("sha256") != found:
        raise ReplayError(f"step {number}: {path} has sha256 {found}, the plan expects {step.get('sha256')}")
    needed = {INGEST: ("label",), STAGE: (), COMPILE: ("label", "session")}[kind]
    missing = [name for name in needed if not isinstance(step.get(name), str) or not step[name]]
    if missing:
        raise ReplayError(f"step {number}: a {kind} step needs {', '.join(missing)}")
    return {"kind": kind, "path": str(path), "sha256": found, **{name: step[name] for name in needed}}


def load_plan(plan_path: Path) -> tuple[dict[str, Any], str]:
    try:
        data = json.loads(plan_path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ReplayError(f"{plan_path} is not a JSON plan: {error}") from error
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list) or not steps or not all(isinstance(step, dict) for step in steps):
        raise ReplayError(f"{plan_path} needs a non-empty list of steps")
    folder = plan_path.absolute().parent
    plan = {"steps": [resolved_step(folder, number, step) for number, step in enumerate(steps, start=1)]}
    canonical = json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return plan, f"replay-{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


def checked_text(number: int, step: Mapping[str, str], newline: str | None = None) -> str:
    path = Path(step["path"])
    if file_sha256(path) != step["sha256"]:
        raise RejectedStepError(number, [f"{path} changed after the plan started; its sha256 is not {step['sha256']}"])
    with path.open(encoding="utf-8", newline=newline) as opened:
        return opened.read()


def settled(number: int, result: CheckpointResult) -> Outcome:
    if result.braked:
        raise BrakeStepError(
            number,
            [
                f"verify {result.verify}",
                f"validate conforms {result.validation is not None and result.validation.conforms}",
            ],
        )
    blocks = [*result.blocks, *(() if result.written is None else (result.written,))]
    if not result.compiled:
        failing = [block for block in blocks if block.verdict != str(Verdict.ACCEPTED)]
        reasons = [reason for block in failing for reason in block.reasons]
        if all(block.verdict == str(Verdict.TIMEOUT) for block in failing):
            raise TransientStepError(number, reasons)
        raise RejectedStepError(number, reasons)
    return Outcome(sum(len(block.records) for block in blocks), result.checkpoint)


def replacement_reasons(written: Ingested) -> list[str]:
    return [
        f"{item['position']}: unpaired surrogate code points replaced by U+FFFD: {item['code_points']}"
        for item in written.replaced
    ]


def ingested(runtime: Runtime, store: Store, root: Path, number: int, step: Mapping[str, str]) -> Outcome:
    checked_text(number, step)
    source = transcript.read(Path(step["path"]))
    units = [unit_iri(source, unit) for unit in source.units]
    if all(store.record_entry(iri) is not None for iri in units) and not journal.staged_entries(runtime.store_path):
        return Outcome(0, skipped=True, replaced=replacements(source))
    written = write_source(store, source, root)
    sessions = list(dict.fromkeys(unit.container_id for unit in source.units))
    result = checkpoint(
        runtime.kernel,
        store,
        runtime.store_path,
        step["label"],
        None,
        root,
        local_now(),
        DEFAULT_COMPILE_LIMIT_S,
        sessions,
    )
    try:
        outcome = settled(number, result)
    except StepFailure as failure:
        raise type(failure)(number, [*failure.reasons, *replacement_reasons(written)]) from failure
    return Outcome(len(written.staged) + outcome.records, replaced=written.replaced)


def accepted(store: Store, iri: str) -> bool:
    return store.record_entry(iri) is not None and store.state(iri).state is RecordState.ACCEPTED


def staged(runtime: Runtime, store: Store, root: Path, number: int, step: Mapping[str, str]) -> Outcome:
    body = checked_text(number, step)
    records = [record.record_iri for record in split_records(body, runtime.kernel.facts)]
    if any(entry.body == body for entry in journal.staged_entries(runtime.store_path)) or all(
        accepted(store, iri) for iri in records
    ):
        return Outcome(0, skipped=True)
    note_turtle(runtime.store_path, body, runtime.kernel.facts)
    return Outcome(len(records))


def compiled(runtime: Runtime, store: Store, root: Path, number: int, step: Mapping[str, str]) -> Outcome:
    body = checked_text(number, step, newline=KEEP_LINE_BREAKS)
    found = resume(runtime.kernel, store, runtime.store_path, step["label"])
    present = any(item["text"] == body for item in found["checkpoints"])
    if present and not found["journal"]:
        return Outcome(0, skipped=True)
    result = checkpoint(
        runtime.kernel, store, runtime.store_path, step["label"], None if present else body, root, step["session"]
    )
    return settled(number, result)


STEPS: dict[str, Callable[[Runtime, Store, Path, int, Mapping[str, str]], Outcome]] = {
    INGEST: ingested,
    STAGE: staged,
    COMPILE: compiled,
}


def run_plan_step(root: str, number: int, step: dict[str, str]) -> dict[str, Any]:
    runtime = active()
    runtime.step = number
    try:
        with runtime.open_store(runtime.store_path, runtime.kernel) as store:
            outcome = STEPS[step["kind"]](runtime, store, Path(root), number, step)
    except StoreLockedError as error:
        raise TransientStepError(number, [str(error)]) from error
    runtime.pause(AFTER_WRITE, number)
    return {**asdict(outcome), "step": number, "kind": step["kind"], "executor_pid": os.getpid()}


def transient(error: BaseException) -> bool:
    return isinstance(error, TransientStepError)


def step_name(number: int, kind: str) -> str:
    return f"{number:03d} {kind}"


def step_options(policy: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "retries_allowed": True,
        "durable_retries": True,
        "max_attempts": policy["max_attempts"],
        "interval_seconds": policy["interval_s"],
        "backoff_rate": policy["backoff_rate"],
        "should_retry": transient,
    }


@DBOS.workflow(name=WORKFLOW_NAME)
def replay_plan(plan: dict[str, Any], root: str, policy: dict[str, Any]) -> list[dict[str, Any]]:
    options = step_options(policy)
    outputs = []
    for number, step in enumerate(plan["steps"], start=1):
        named = {**options, "name": step_name(number, step["kind"])}
        outputs.append(DBOS.run_step(named, run_plan_step, root, number, step))
        active().pause(AFTER_STEP, number)
    return outputs


@contextlib.contextmanager
def replay_lock(directory: Path) -> Iterator[None]:
    descriptor = os.open(directory / REPLAY_LOCK, os.O_RDWR | os.O_CREAT, LOCK_FILE_MODE)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ReplayError(f"another vartari replay is running on {directory.parent}") from error
        yield
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def launched(store_path: Path) -> Iterator[None]:
    DBOS(
        config={
            "name": APPLICATION,
            "system_database_url": system_database_url(store_path),
            "application_version": APPLICATION_VERSION,
            "log_level": DBOS_LOG_LEVEL,
        }
    )
    try:
        DBOS.launch()
        yield
    finally:
        DBOS.destroy()


def recovered_since(launched_ms: int) -> list[str]:
    workflows = DBOS.list_workflows(name=WORKFLOW_NAME, app_version=APPLICATION_VERSION)
    return [
        item.workflow_id
        for item in workflows
        if item.status in (PENDING, ENQUEUED) or (item.updated_at or 0) >= launched_ms
    ]


def runnable_id(plan_id: str) -> str:
    stored = {item.workflow_id: item for item in DBOS.list_workflows(workflow_id_prefix=plan_id)}
    found = plan_id
    retry = 0
    while found in stored and stored[found].status == ERROR and not isinstance(stored[found].error, RejectedStepError):
        retry += 1
        found = f"{plan_id}-retry-{retry}"
    return found


def finished(handle: WorkflowHandle[Any]) -> dict[str, Any]:
    with contextlib.suppress(Exception):
        handle.get_result()
    [workflow] = DBOS.list_workflows(workflow_ids=[handle.workflow_id])
    return described(workflow, DBOS.list_workflow_steps(handle.workflow_id))


def run(
    plan_path: Path,
    store_path: Path,
    root: Path,
    open_kernel: KernelOpener,
    *,
    policy: RetryPolicy | None = None,
    open_store: StoreOpener = open_kernel_store,
    pause: Pause = no_pause,
) -> dict[str, Any]:
    plan, workflow_id = load_plan(plan_path)
    directory = journal.private_dir(store_path, durable_dir(store_path))
    with replay_lock(directory), open_kernel() as kernel:
        ACTIVE[RUNTIME] = Runtime(store_path, kernel, open_store, pause)
        try:
            launched_ms = int(time.time() * 1000)
            with launched(store_path):
                recovered = [finished(DBOS.retrieve_workflow(found)) for found in recovered_since(launched_ms)]
                workflow_id = runnable_id(workflow_id)
                with SetWorkflowID(workflow_id):
                    handle = DBOS.start_workflow(replay_plan, plan, str(root), asdict(policy or RetryPolicy()))
                others = [item for item in recovered if item["workflow"] != workflow_id]
                return {**finished(handle), "recovered": others}
        finally:
            ACTIVE.clear()


def status(store_path: Path) -> dict[str, Any]:
    if not (durable_dir(store_path) / SYSTEM_DATABASE).is_file():
        return {"workflows": []}
    client = DBOSClient(system_database_url=system_database_url(store_path))
    try:
        workflows = client.list_workflows(name=WORKFLOW_NAME)
        return {"workflows": [described(item, client.list_workflow_steps(item.workflow_id)) for item in workflows]}
    finally:
        client.destroy()


def local_time(epoch_ms: int | None) -> str | None:
    if epoch_ms is None:
        return None
    return datetime.fromtimestamp(epoch_ms / 1000).astimezone().isoformat(timespec="milliseconds")


def error_json(error: BaseException | None) -> dict[str, Any] | None:
    if error is None:
        return None
    return {
        "type": type(error).__name__,
        "message": str(error),
        "step": getattr(error, "step", None),
        "reasons": list(getattr(error, "reasons", [])),
    }


def grouped(rows: Sequence[StepInfo]) -> tuple[dict[int, list[StepInfo]], dict[int, list[float]]]:
    attempts: dict[int, list[StepInfo]] = {}
    waits: dict[int, list[float]] = {}
    number = 0
    for row in sorted(rows, key=lambda item: item["function_id"]):
        if row["function_name"] == SLEEP_STEP:
            started = (row["started_at_epoch_ms"] or 0) / 1000
            waits.setdefault(number, []).append(round(float(row["output"]) - started, 3))
            continue
        number = int(row["function_name"].split(" ", 1)[0])
        attempts.setdefault(number, []).append(row)
    return attempts, waits


def attempt_json(row: StepInfo, final: bool) -> dict[str, Any]:
    state = SUCCEEDED if row["error"] is None else (FAILED if final else RETRIED)
    return {
        "state": state,
        "error": None if row["error"] is None else str(row["error"]),
        "started_at": local_time(row["started_at_epoch_ms"]),
        "completed_at": local_time(row["completed_at_epoch_ms"]),
    }


def step_json(
    number: int, kind: str, rows: list[StepInfo], waits: list[float], pending: bool, unrecorded_state: str
) -> dict[str, Any]:
    attempts = [attempt_json(row, not pending and index == len(rows) - 1) for index, row in enumerate(rows)]
    output = rows[-1]["output"] if rows and rows[-1]["error"] is None else None
    replaced = None if output is None else output.get("replaced")
    return {
        "step": number,
        "kind": kind,
        "state": attempts[-1]["state"] if attempts else unrecorded_state,
        "skipped": None if output is None else output["skipped"],
        "records": None if output is None else output["records"],
        "checkpoint": None if output is None else output["checkpoint"],
        "executor_pid": None if output is None else output["executor_pid"],
        "attempts": attempts,
        "waits_s": waits,
        **({"replaced": list(replaced)} if replaced else {}),
    }


def described(workflow: WorkflowStatus, rows: Sequence[StepInfo]) -> dict[str, Any]:
    plan = workflow.input["args"][0] if workflow.input else {"steps": []}
    attempts, waits = grouped(rows)
    steps = []
    running = workflow.status == PENDING
    for number, step in enumerate(plan["steps"], start=1):
        recorded = attempts.get(number, [])
        state = RUNNING if running else NOT_STARTED
        steps.append(
            step_json(number, step["kind"], recorded, waits.get(number, []), workflow.status == PENDING, state)
        )
        running = running and bool(recorded) and recorded[-1]["error"] is None
    return {
        "workflow": workflow.workflow_id,
        "status": workflow.status,
        "created_at": local_time(workflow.created_at),
        "updated_at": local_time(workflow.updated_at),
        "steps": steps,
        "error": error_json(workflow.error),
    }
