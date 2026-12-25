import datetime
import hashlib
import json
from collections import Counter
from pathlib import Path

from vartari.adapters import SourceError, SourceRead, SourceUnit, input_log
from vartari.adapters.claude_code import (
    MODEL_CHANNEL,
    USER_CHANNEL,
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
EXTENSION_MESSAGE = "custom_message"
ASSISTANT = "assistant"
USER = "user"
SYSTEM = "system"
END_TURN = "stop"
ROLES_OF_NO_PERSON = frozenset({SYSTEM, "toolResult", "custom", "branchSummary", "compactionSummary"})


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


def parent_message(record: dict, records: dict[str, dict]) -> dict | None:
    seen: set[str] = set()
    parent_id = record.get("parentId")
    while isinstance(parent_id, str) and parent_id in records and parent_id not in seen:
        seen.add(parent_id)
        parent = records[parent_id]
        if parent.get("type") == EXTENSION_MESSAGE:
            return None
        if parent.get("type") == MESSAGE and message_of(parent).get("role") != SYSTEM:
            return parent
        parent_id = parent.get("parentId")
    return None


def moment_of(record: dict) -> datetime.datetime:
    try:
        return input_log.moment(record.get("timestamp"))
    except SourceError as error:
        raise SourceError(f"entry {record['id']}: {error}") from error


def stored_messages(log: input_log.InputLog, entries: list[dict]) -> dict[str, str | None]:
    messages = [
        (moment_of(record), record["id"])
        for record in entries
        if record.get("type") == MESSAGE and message_of(record).get("role") == USER
    ]
    return {
        logged.position: next((position for stored_at, position in messages if stored_at >= logged.moment), None)
        for logged in log.inputs
    }


def reply_targets(log: input_log.InputLog, entries: list[dict], replies: set[str]) -> dict[str, str]:
    records = {record["id"]: record for record in entries if isinstance(record.get("id"), str)}
    stored = stored_messages(log, entries)
    claims = Counter(stored.values())
    targets = {}
    for logged in log.inputs:
        position = stored[logged.position]
        if position is None or claims[position] != 1:
            continue
        parent = parent_message(records[position], records)
        if parent is not None and parent["id"] in replies and moment_of(parent) <= logged.moment:
            targets[logged.position] = parent["id"]
    return targets


def user_units(session: str, log: input_log.InputLog, targets: dict[str, str]) -> list[SourceUnit]:
    return [
        SourceUnit(
            session,
            logged.position,
            logged.time,
            USER_CHANNEL,
            logged.text,
            replies_to=targets.get(logged.position),
            container_kind=input_log.CONTAINER_KIND,
            container_hash=log.content_hash,
        )
        for logged in log.inputs
        if logged.source == input_log.INTERACTIVE and logged.text
    ]


def session_id(number: int, header: dict) -> str:
    try:
        return identifier(header, "id")
    except KeyError as error:
        raise SourceError(f"line {number}: the session header lacks {error}") from error


def read(path: Path, log_folder: Path | None = None) -> SourceRead:
    return read_complete(complete_lines(path), log_folder)


def read_complete(complete: bytes, log_folder: Path | None = None) -> SourceRead:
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
    read_units = [line_unit(number, session, record, unclassified) for number, record in records[1:]]
    units = [unit for unit in read_units if unit is not None]
    log = None if log_folder is None else input_log.read(log_folder, session)
    if log is not None:
        entries = [record for _, record in records[1:]]
        units += user_units(session, log, reply_targets(log, entries, {unit.position for unit in units}))
    directory = header.get("cwd")
    return SourceRead(
        SOURCE_SYSTEM,
        CONTAINER_KIND,
        f"sha256:{hashlib.sha256(complete).hexdigest()}",
        tuple(units),
        tuple(unclassified),
        (directory,) if isinstance(directory, str) else (),
    )
