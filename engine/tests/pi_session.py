import json
from pathlib import Path

SESSION = "01a2ac27-438b-747a-946c-66329bb44d53"
MODEL = "gemini-3.5-flash-lite"


def at(second: int) -> str:
    return f"2026-12-25T07:43:{second:02d}.000Z"


def entry(position: str, parent: str | None, second: int, kind: str = "message", **fields: object) -> dict:
    return {"type": kind, "id": position, "parentId": parent, "timestamp": at(second), **fields}


def message(position: str, parent: str | None, second: int, role: object, content: object, **fields: object) -> dict:
    return entry(position, parent, second, message={"role": role, "content": content, **fields})


def user(position: str, parent: str | None, second: int, text: str) -> dict:
    return message(position, parent, second, "user", [{"type": "text", "text": text}])


def reply(position: str, parent: str | None, second: int, text: object, stop_reason: str = "stop") -> dict:
    content = [{"type": "thinking", "thinking": "private reasoning"}, {"type": "text", "text": text}]
    return message(position, parent, second, "assistant", content, model=MODEL, stopReason=stop_reason)


def session_file(folder: Path, entries: list[dict]) -> Path:
    header = {"type": "session", "version": 3, "id": SESSION, "timestamp": at(0), "cwd": "/work/project"}
    path = folder / "pi-session.jsonl"
    path.write_text("".join(f"{json.dumps(line)}\n" for line in [header, *entries]), encoding="utf-8")
    return path


def logged(second: int, text: str, source: str = "interactive") -> dict:
    return {"version": 1, "session": SESSION, "time": at(second), "source": source, "text": text}


def write_log(folder: Path, lines: list[dict]) -> Path:
    folder.mkdir()
    (folder / f"{SESSION}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return folder
