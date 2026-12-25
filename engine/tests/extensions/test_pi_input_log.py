import json
import os
import pty
import select
import shutil
import subprocess
import termios
import time
from pathlib import Path

import pytest

from vartari.adapters import transcript

EXTENSION = Path(__file__).resolve().parents[3] / "extensions" / "pi-input-log.js"
SESSION = "session-1"
PROMPT = "Reply with the single word ok."
STUB = """
const { default: register } = await import(process.argv[2]);
const handlers = [];
register({ on: (name, handler) => handlers.push([name, handler]) });
const told = [];
const returned = [];
for (const { source, text, saved, mode } of JSON.parse(process.argv[3])) {
  const sessionManager = {
    getSessionId: () => "session-1",
    getSessionFile: () => (saved ? "/sessions/session-1.jsonl" : undefined),
  };
  const context = { mode, sessionManager, ui: { notify: (words) => told.push(words) } };
  for (const [, handler] of handlers) returned.push(handler({ type: "input", source, text }, context) ?? null);
}
console.log(JSON.stringify({ names: handlers.map(([name]) => name), told, returned }));
"""

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
needs_pi_and_a_model = pytest.mark.skipif(
    shutil.which("pi") is None or "GEMINI_API_KEY" not in os.environ, reason="needs pi and GEMINI_API_KEY"
)


def given(text: str, source: str = "interactive", saved: bool = True, mode: str = "tui") -> dict:
    return {"source": source, "text": text, "saved": saved, "mode": mode}


def run_stub(tmp_path: Path, folder: Path | None, inputs: list[dict]) -> dict:
    module = tmp_path / "pi-input-log.mjs"
    module.write_bytes(EXTENSION.read_bytes())
    stub = tmp_path / "stub.mjs"
    stub.write_text(STUB, encoding="utf-8")
    environment = {name: value for name, value in os.environ.items() if name != "VARTARI_INPUT_LOG"}
    if folder is not None:
        environment["VARTARI_INPUT_LOG"] = str(folder)
    ran = subprocess.run(
        ["node", str(stub), module.as_uri(), json.dumps(inputs)],
        check=False,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


def logged_lines(folder: Path) -> list[dict]:
    (path,) = folder.iterdir()
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@needs_node
def test_should_do_nothing_when_no_folder_is_named(tmp_path: Path) -> None:
    before = {"pi-input-log.mjs", "stub.mjs"}
    assert run_stub(tmp_path, None, [given("words")])["names"] == []
    assert {path.name for path in tmp_path.iterdir()} == before


@needs_node
def test_should_append_one_line_for_each_input_with_the_source_that_pi_states(tmp_path: Path) -> None:
    folder = tmp_path / "missing" / "log"
    ran = run_stub(tmp_path, folder, [given("two\nlines 次"), given("sent", "extension"), given("asked", "rpc")])
    assert ran == {"names": ["input"], "told": [], "returned": [None, None, None]}
    lines = logged_lines(folder)
    assert [path.name for path in folder.iterdir()] == [f"{SESSION}.jsonl"]
    assert [set(line) for line in lines] == [{"version", "session", "time", "source", "text"}] * 3
    assert [(line["version"], line["session"], line["source"], line["text"]) for line in lines] == [
        (1, SESSION, "interactive", "two\nlines 次"),
        (1, SESSION, "extension", "sent"),
        (1, SESSION, "rpc", "asked"),
    ]
    assert all(line["time"].endswith("Z") for line in lines)


@needs_node
def test_should_make_the_folder_and_the_file_readable_by_the_owner_only(tmp_path: Path) -> None:
    folder = tmp_path / "log"
    run_stub(tmp_path, folder, [given("words")])
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / f"{SESSION}.jsonl").stat().st_mode & 0o777 == 0o600


@needs_node
def test_should_write_nothing_for_a_session_that_pi_does_not_save(tmp_path: Path) -> None:
    run_stub(tmp_path, tmp_path / "log", [given("words", saved=False)])
    assert not (tmp_path / "log").exists()


@needs_node
@pytest.mark.parametrize("mode", ["print", "json", "a-later-mode"])
def test_should_write_nothing_in_a_mode_in_which_nobody_can_type(tmp_path: Path, mode: str) -> None:
    run_stub(tmp_path, tmp_path / "log", [given("words", mode=mode)])
    assert not (tmp_path / "log").exists()


@needs_node
@pytest.mark.parametrize("mode", ["tui", "rpc"])
def test_should_let_the_turn_go_on_when_the_log_cannot_be_written(tmp_path: Path, mode: str) -> None:
    occupied = tmp_path / "a-file"
    occupied.write_text("", encoding="utf-8")
    ran = run_stub(tmp_path, occupied / "log", [given("words", mode=mode)])
    assert ran["returned"] == [None]
    assert [words.startswith("vartari input log not written:") for words in ran["told"]] == [True]


def pi_command(tmp_path: Path, *arguments: str) -> list[str]:
    options = [
        "--offline",
        "--no-approve",
        "-ne",
        "-ns",
        "-nc",
        "-np",
        "-nt",
        "--no-mcp",
        "--no-themes",
        "--thinking",
        "off",
    ]
    model = ["--provider", "google", "--model", "gemini-3.5-flash-lite"]
    folders = ["--agent-dir", str(tmp_path / "agent"), "--session-dir", str(tmp_path / "sessions")]
    return ["pi", *folders, *options, *model, "-e", str(EXTENSION), *arguments]


def channels_read(tmp_path: Path) -> list[str]:
    return [unit.channel for path in (tmp_path / "sessions").glob("*.jsonl") for unit in transcript.read(path).units]


@needs_pi_and_a_model
def test_should_save_no_words_of_the_user_from_a_print_run_that_inherits_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VARTARI_INPUT_LOG", str(tmp_path / "log"))
    ran = subprocess.run(
        pi_command(tmp_path, "-p", PROMPT),
        check=False,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert ran.returncode == 0, ran.stderr
    assert not (tmp_path / "log").exists()
    assert channels_read(tmp_path) == ["model"]


def screen_is_quiet(terminal: int, seconds: float) -> bool:
    readable, _, _ = select.select([terminal], [], [], seconds)
    if readable:
        os.read(terminal, 65536)
    return not readable


@needs_pi_and_a_model
def test_should_save_the_words_typed_in_the_screen_of_a_real_pi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VARTARI_INPUT_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("TERM", "xterm-256color")
    terminal, screen = pty.openpty()
    termios.tcsetwinsize(terminal, (40, 140))
    running = subprocess.Popen(
        pi_command(tmp_path), cwd=tmp_path, stdin=screen, stdout=screen, stderr=screen, start_new_session=True
    )
    os.close(screen)
    deadline = time.monotonic() + 60
    try:
        for keys in (None, PROMPT.encode(), b"\r"):
            if keys is not None:
                os.write(terminal, keys)
            while not screen_is_quiet(terminal, 1.5):
                assert time.monotonic() < deadline
        while channels_read(tmp_path) != ["model", "user"]:
            assert time.monotonic() < deadline
            screen_is_quiet(terminal, 0.2)
    finally:
        running.kill()
        running.wait()
        os.close(terminal)
    assert [(line["source"], line["text"]) for line in logged_lines(tmp_path / "log")] == [("interactive", PROMPT)]
