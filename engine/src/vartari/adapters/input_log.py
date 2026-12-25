import datetime
import hashlib
from dataclasses import dataclass
from pathlib import Path

from vartari.adapters import SourceError
from vartari.adapters.claude_code import complete_lines, date_time, identifier, parsed_record

VERSION = 1
CONTAINER_KIND = "input-log"
INTERACTIVE = "interactive"


@dataclass(frozen=True)
class LoggedInput:
    position: str
    time: str
    moment: datetime.datetime
    source: str
    text: str


@dataclass(frozen=True)
class InputLog:
    content_hash: str
    inputs: tuple[LoggedInput, ...]


def moment(value: object) -> datetime.datetime:
    try:
        parsed = datetime.datetime.fromisoformat(date_time(value))
    except SourceError:
        raise
    except ValueError as error:
        raise SourceError(f"the time {value!r} cannot be compared: {error}") from error
    if parsed.tzinfo is None:
        raise SourceError(f"the time {value!r} has no offset")
    return parsed


def logged_input(number: int, record: dict) -> LoggedInput:
    if record["version"] != VERSION:
        raise SourceError(f"the version {record['version']!r} is not supported")
    return LoggedInput(
        f"input:{number}:{record['time']}",
        record["time"],
        moment(record["time"]),
        identifier(record, "source"),
        identifier(record, "text"),
    )


def session_inputs(lines: list[str], session: str) -> tuple[LoggedInput, ...]:
    inputs = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        record = parsed_record(number, line)
        try:
            logged = logged_input(number, record)
            if identifier(record, "session") == session:
                inputs.append(logged)
        except KeyError as error:
            raise SourceError(f"line {number}: the record lacks {error}") from error
        except SourceError as error:
            raise SourceError(f"line {number}: {error}") from error
    return tuple(inputs)


def read(folder: Path, session: str) -> InputLog | None:
    path = folder / f"{session}.jsonl"
    if not path.is_file():
        return None
    complete = complete_lines(path)
    try:
        inputs = session_inputs(complete.decode("utf-8").split("\n"), session)
    except SourceError as error:
        raise SourceError(f"input log {path.name}: {error}") from error
    return InputLog(f"sha256:{hashlib.sha256(complete).hexdigest()}", inputs)
