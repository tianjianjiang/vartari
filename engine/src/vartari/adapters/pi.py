import hashlib
import json
from pathlib import Path

from vartari.adapters import SourceError, SourceRead, SourceUnit
from vartari.adapters.claude_code import (
    MODEL_CHANNEL,
    blocks_text,
    complete_lines,
    date_time,
    identifier,
    message_of,
    parsed_record,
)

SOURCE_SYSTEM = "pi"
CONTAINER_KIND = "session-transcript"
HEADER = "session"
MESSAGE = "message"
ASSISTANT = "assistant"
END_TURN = "stop"
ROLES_OF_NO_PERSON = frozenset({"system", "toolResult", "custom", "branchSummary", "compactionSummary"})


def is_session(complete: bytes) -> bool:
    try:
        header = json.loads(complete.lstrip().partition(b"\n")[0])
    except ValueError:
        return False
    return isinstance(header, dict) and header.get("type") == HEADER


def model_unit(session: str, record: dict) -> SourceUnit | None:
    message = message_of(record)
    text = blocks_text(message.get("content"))
    if message.get("stopReason") != END_TURN or not text:
        return None
    return SourceUnit(
        session,
        identifier(record, "id"),
        date_time(record["timestamp"]),
        MODEL_CHANNEL,
        text,
        activity=message.get("model"),
    )


def record_unit(session: str, record: dict, unclassified: list[str]) -> SourceUnit | None:
    if record.get("type") != MESSAGE:
        return None
    role = message_of(record).get("role")
    if role == ASSISTANT:
        return model_unit(session, record)
    if not isinstance(role, str) or role not in ROLES_OF_NO_PERSON:
        unclassified.append(identifier(record, "id"))
    return None


def line_unit(number: int, session: str, record: dict, unclassified: list[str]) -> SourceUnit | None:
    try:
        return record_unit(session, record, unclassified)
    except KeyError as error:
        raise SourceError(f"line {number}: the record lacks {error}") from error
    except SourceError as error:
        raise SourceError(f"line {number}: {error}") from error


def session_id(number: int, header: dict) -> str:
    try:
        return identifier(header, "id")
    except KeyError as error:
        raise SourceError(f"line {number}: the session header lacks {error}") from error


def read(path: Path) -> SourceRead:
    return read_complete(complete_lines(path))


def read_complete(complete: bytes) -> SourceRead:
    records = [
        (number, parsed_record(number, line))
        for number, line in enumerate(complete.decode("utf-8").split("\n"), start=1)
        if line.strip()
    ]
    if not records:
        raise SourceError("the session header is not a complete line")
    header_number, header = records[0]
    session = session_id(header_number, header)
    unclassified: list[str] = []
    units = [line_unit(number, session, record, unclassified) for number, record in records[1:]]
    directory = header.get("cwd")
    return SourceRead(
        SOURCE_SYSTEM,
        CONTAINER_KIND,
        f"sha256:{hashlib.sha256(complete).hexdigest()}",
        tuple(unit for unit in units if unit is not None),
        tuple(unclassified),
        (directory,) if isinstance(directory, str) else (),
    )
