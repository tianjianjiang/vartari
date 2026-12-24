import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Self

import owlready2
import rdflib
from rdflib import OWL, RDF

from vartari.hashing import file_sha256

SERVER_CLASS = "HermitServer"
JAVA_SOURCE = Path(__file__).resolve().parent / "java" / f"{SERVER_CLASS}.java"
CACHE_DIR_ENV = "VARTARI_CACHE_DIR"
HERMIT_CACHE_NAME = "hermit"
CACHE_KEY_DIGITS = 16
HERMIT_JAR = Path(owlready2.__file__).resolve().parent / "hermit" / "HermiT.jar"
HERMIT_JAR_SHA256 = "97e53f519720a0a2e328556e03b806aa239347c85e57637a935e6433ed2ad3a8"
JAVA_RELEASE = "21"
JAVA_EXECUTABLE = "java"
DEFAULT_MAX_HEAP = "2000m"
DEFAULT_STARTUP_TIMEOUT_S = 120.0
QUIT_WAIT_S = 10.0
NS_PER_MS = 1_000_000
CHECK_MODES = ("whole", "khop1", "khop2", "star", "bot")
OUTCOME_PENDING = "pending"
OUTCOME_INCONSISTENT = "inconsistent"
OUTCOME_CONSISTENT = "consistent"
OUTCOME_UNSATISFIABLE = "unsatisfiable-classes"


class HermitServerError(RuntimeError):
    pass


@dataclass(frozen=True)
class StartupTiming:
    spawn_to_ready_ms: float
    jvm_start_to_main_ms: float
    load_tbox_ms: float
    tbox_axioms: int
    available_processors: int
    java_version: str


@dataclass(frozen=True)
class DlResult:
    consistent: bool | None
    timed_out: bool
    unsatisfiable: int | None = None
    axioms: int | None = None
    round_trip_ms: float = 0.0
    ms: dict[str, float] = field(default_factory=dict)

    @property
    def outcome(self) -> str:
        if self.timed_out:
            return OUTCOME_PENDING
        if not self.consistent:
            return OUTCOME_INCONSISTENT
        return OUTCOME_CONSISTENT if self.unsatisfiable == 0 else OUTCOME_UNSATISFIABLE


def verified_hermit_jar() -> Path:
    actual = file_sha256(HERMIT_JAR)
    if actual != HERMIT_JAR_SHA256:
        raise HermitServerError(f"{HERMIT_JAR} has SHA-256 {actual}, pinned {HERMIT_JAR_SHA256}")
    return HERMIT_JAR


def default_cache_root() -> Path:
    configured = os.environ.get(CACHE_DIR_ENV)
    return Path(configured) if configured else Path.home() / ".cache" / "vartari"


def classes_key(source: Path) -> str:
    return f"{file_sha256(source)[:CACHE_KEY_DIGITS]}-{HERMIT_JAR_SHA256[:CACHE_KEY_DIGITS]}-{JAVA_RELEASE}"


def is_compiled(classes_dir: Path) -> bool:
    return (classes_dir / f"{SERVER_CLASS}.class").is_file()


def compile_classes(source: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    command = ["javac", "--release", JAVA_RELEASE, "-cp", str(verified_hermit_jar())]
    command += ["-d", str(out_dir), str(source)]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise HermitServerError(f"javac failed: {completed.stderr.strip()}")


def classes_dir(source: Path = JAVA_SOURCE, cache_root: Path | None = None) -> Path:
    return (default_cache_root() if cache_root is None else cache_root) / HERMIT_CACHE_NAME / classes_key(source)


def ensure_compiled(source: Path = JAVA_SOURCE, cache_root: Path | None = None) -> Path:
    compiled = classes_dir(source, cache_root)
    if is_compiled(compiled):
        return compiled
    compiled.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{compiled.name}-", dir=compiled.parent))
    try:
        compile_classes(source, staging)
        try:
            os.replace(staging, compiled)
        except OSError:
            if not is_compiled(compiled):
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return compiled


def write_abox_nt(triples: Iterable[tuple[Any, Any, Any]], path: Path) -> int:
    graph = rdflib.Graph()
    for triple in triples:
        graph.add(triple)
    headers = {subject for subject in graph.subjects(RDF.type, OWL.Ontology)}
    for subject in headers:
        graph.remove((subject, None, None))
    write_sorted_nt(graph, path)
    return len(graph)


def write_sorted_nt(graph: rdflib.Graph, path: Path) -> Path:
    text = graph.serialize(format="nt", encoding="utf-8").decode("utf-8")
    lines = sorted(line for line in text.splitlines() if line.strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def write_tbox_nt(tbox_ttl: Path, path: Path) -> Path:
    return write_sorted_nt(rdflib.Graph().parse(tbox_ttl, format="turtle"), path)


def read_lines(stream: IO[str], lines: "queue.Queue[str | None]") -> None:
    for line in stream:
        lines.put(line)
    lines.put(None)


class HermitClient:
    def __init__(
        self,
        tbox_nt: Path,
        timeout_s: float,
        *,
        threads: int = 1,
        java: str = JAVA_EXECUTABLE,
        max_heap: str = DEFAULT_MAX_HEAP,
        startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
    ) -> None:
        self.tbox_nt = tbox_nt
        self.timeout_s = timeout_s
        self.threads = threads
        self.java = java
        self.max_heap = max_heap
        self.startup_timeout_s = startup_timeout_s
        self.classes_dir = ensure_compiled()
        self.jar = verified_hermit_jar()
        self.startups: list[StartupTiming] = []
        self.respawns = 0
        self.process: subprocess.Popen[str] | None = None
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.spawn()

    def command(self) -> list[str]:
        return [
            self.java,
            f"-XX:ActiveProcessorCount={self.threads}",
            f"-Xmx{self.max_heap}",
            "-cp",
            f"{self.jar}:{self.classes_dir}",
            SERVER_CLASS,
        ]

    def spawn(self) -> StartupTiming:
        started = time.perf_counter_ns()
        self.process = subprocess.Popen(
            self.command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self.lines = queue.Queue()
        assert self.process.stdout is not None
        threading.Thread(target=read_lines, args=(self.process.stdout, self.lines), daemon=True).start()
        ready = self.receive(self.startup_timeout_s)
        if ready is None or ready.get("op") != "ready":
            self.kill()
            raise HermitServerError(f"server did not start: {ready}")
        spawn_to_ready_ms = (time.perf_counter_ns() - started) / NS_PER_MS
        loaded_started = time.perf_counter_ns()
        loaded = self.request({"op": "load_tbox", "path": str(self.tbox_nt)}, self.startup_timeout_s)
        if loaded is None or "error" in loaded:
            self.kill()
            raise HermitServerError(f"load_tbox failed: {loaded}")
        timing = StartupTiming(
            spawn_to_ready_ms=spawn_to_ready_ms,
            jvm_start_to_main_ms=float(ready["jvm_start_to_main_ms"]),
            load_tbox_ms=(time.perf_counter_ns() - loaded_started) / NS_PER_MS,
            tbox_axioms=int(loaded["axioms"]),
            available_processors=int(ready["available_processors"]),
            java_version=str(ready["java_version"]),
        )
        self.startups.append(timing)
        return timing

    def receive(self, timeout_s: float) -> dict[str, Any] | None:
        try:
            line = self.lines.get(timeout=timeout_s)
        except queue.Empty:
            return None
        if line is None:
            raise HermitServerError("server closed its output")
        return json.loads(line)

    def request(self, payload: dict[str, Any], timeout_s: float) -> dict[str, Any] | None:
        assert self.process is not None and self.process.stdin is not None
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()
        return self.receive(timeout_s)

    def check(self, nt_path: Path, mode: str, seeds: Sequence[str] = (), *, timeout_s: float | None = None) -> DlResult:
        return self.checked({"nt": str(nt_path)}, mode, seeds, timeout_s)

    def check_body(
        self, body: str, mode: str, seeds: Sequence[str] = (), *, timeout_s: float | None = None
    ) -> DlResult:
        return self.checked({"body": body}, mode, seeds, timeout_s)

    def checked(self, source: dict[str, str], mode: str, seeds: Sequence[str], timeout_s: float | None) -> DlResult:
        if mode not in CHECK_MODES:
            raise ValueError(f"mode {mode!r} is not one of {CHECK_MODES}")
        payload = {"op": "check", **source, "mode": mode, "seeds": list(seeds)}
        started = time.perf_counter_ns()
        response = self.request(payload, self.timeout_s if timeout_s is None else timeout_s)
        round_trip_ms = (time.perf_counter_ns() - started) / NS_PER_MS
        if response is None:
            self.kill()
            self.respawns += 1
            self.spawn()
            return DlResult(consistent=None, timed_out=True, round_trip_ms=round_trip_ms)
        if "error" in response:
            raise HermitServerError(response["error"])
        return DlResult(
            consistent=bool(response["consistent"]),
            timed_out=False,
            unsatisfiable=int(response["unsatisfiable"]),
            axioms=int(response["axioms"]),
            round_trip_ms=round_trip_ms,
            ms={name: float(value) for name, value in response["ms"].items()},
        )

    def kill(self) -> None:
        if self.process is None:
            return
        self.process.kill()
        self.process.wait()
        self.process = None

    def close(self) -> None:
        if self.process is None:
            return
        try:
            assert self.process.stdin is not None
            self.process.stdin.write(json.dumps({"op": "quit"}) + "\n")
            self.process.stdin.flush()
            self.process.stdin.close()
            self.process.wait(timeout=QUIT_WAIT_S)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        self.process = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.close()
