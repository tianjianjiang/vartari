import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path

from vartari.adapters import SnapshotUse, SourceError, SourceRead, SourceUnit, claude_code

MAIL_PREFIX = "──── From:"
ORCA_ENTRYPOINT = "orca"
CLIENT = "client"
HOST = "host"
AGENT = "agent"
PERSON_KINDS = frozenset({"user", None})
TYPED_BY = "typed_by"
TYPED_BY_PERSON = frozenset({"host", "device"})
CONFLICT = "conflict"
UNMATCHED = "unmatched"
USER_CASE = "a"
NOT_TYPED_CASE = "g"
MAIL_CASES = frozenset({"b", "e"})


@dataclass(frozen=True)
class Candidate:
    record: dict
    observed_at: object
    content: object


@dataclass(frozen=True)
class Snapshot:
    sha256: str
    transcript_sha256: str
    rows: dict[str, list[dict]]


@dataclass(frozen=True)
class Repair:
    source: SourceRead
    cases: dict[str, str]
    snapshot_sha256: str


def transcript_records(complete: bytes) -> list[dict]:
    return [
        claude_code.parsed_record(number, line)
        for number, line in enumerate(complete.decode("utf-8").split("\n"), start=1)
        if line.strip()
    ]


def content_hash(complete: bytes) -> str:
    return f"sha256:{hashlib.sha256(complete).hexdigest()}"


def load_snapshot(path: Path) -> Snapshot:
    data = path.read_bytes()
    try:
        taken = json.loads(data)
        transcript_sha256 = taken["transcript"]["sha256"]
        rows: dict[str, list[dict]] = {}
        for row in taken["rows"]:
            rows.setdefault(row["record_uuid"], []).append(row)
    except (ValueError, KeyError, TypeError) as error:
        raise SourceError(f"the snapshot {path} is not a journal snapshot: {error}") from error
    if any(TYPED_BY not in row for row in taken["rows"]):
        raise SourceError(
            f"the snapshot {path} has a row without {TYPED_BY}, so an older tool took it. Take a new snapshot"
        )
    return Snapshot(f"sha256:{hashlib.sha256(data).hexdigest()}", transcript_sha256, rows)


def candidate(record: dict) -> Candidate | None:
    if record.get("type") == "user":
        blocks = claude_code.blocks_of(claude_code.message_of(record))
        if (
            record.get("promptSource") != claude_code.SDK_SOURCE
            or record.get("entrypoint") != ORCA_ENTRYPOINT
            or "origin" in record
            or record.get("isMeta")
            or any(block.get("type") == "tool_result" for block in blocks)
        ):
            return None
        return Candidate(record, record["timestamp"], claude_code.message_of(record).get("content"))
    attachment = record.get("attachment")
    if (
        record.get("type") != "attachment"
        or not isinstance(attachment, dict)
        or attachment.get("type") != claude_code.QUEUED_COMMAND
        or attachment.get("commandMode") != claude_code.PROMPT_MODE
        or "origin" in attachment
    ):
        return None
    return Candidate(record, attachment["timestamp"], attachment.get("prompt"))


def person_text(content: str | list) -> tuple[str, bool]:
    return claude_code.human_text([{"type": "text", "text": content}] if isinstance(content, str) else content)


def is_mail(content: object) -> bool:
    return isinstance(content, (str, list)) and person_text(content)[0].lstrip().startswith(MAIL_PREFIX)


def journal_case(rows: list[dict], prefixed: bool) -> str:
    facts = {(row["origin"], row["source_kind"]) for row in rows}
    if not facts:
        return "e" if prefixed else "f"
    if len(facts) > 1:
        return CONFLICT
    origin, kind = facts.pop()
    if origin == CLIENT and kind in PERSON_KINDS and not prefixed:
        return USER_CASE if all(row[TYPED_BY] in TYPED_BY_PERSON for row in rows) else NOT_TYPED_CASE
    if kind == AGENT:
        return "b"
    if origin == CLIENT:
        return "c"
    if origin == HOST and kind in PERSON_KINDS:
        return "d"
    return UNMATCHED


def snapshot_use(snapshot: Snapshot, row: dict) -> SnapshotUse:
    return SnapshotUse(
        snapshot.sha256, snapshot.transcript_sha256, row["message_id"], row["origin"], row["source_kind"]
    )


def user_unit(found: Candidate, row: dict, snapshot: Snapshot, unclassified: list[str]) -> SourceUnit | None:
    if not isinstance(found.content, (str, list)):
        unclassified.append(found.record["uuid"])
        return None
    text, whole = person_text(found.content)
    if not whole or not text:
        unclassified.append(found.record["uuid"])
    if not text:
        return None
    unit = claude_code.checked_unit(found.record, found.observed_at, claude_code.USER_CHANNEL, text, None, None)
    return replace(unit, snapshot=snapshot_use(snapshot, row))


def repair(transcript: Path, snapshot_path: Path) -> Repair:
    complete = claude_code.complete_lines(transcript)
    snapshot = load_snapshot(snapshot_path)
    if snapshot.transcript_sha256 != content_hash(complete):
        raise SourceError(
            f"the snapshot {snapshot_path} was taken against {snapshot.transcript_sha256}, "
            f"not against the transcript's {content_hash(complete)}; take a new snapshot"
        )
    records = transcript_records(complete)
    adapter = claude_code.read(transcript)
    indexed = claude_code.by_uuid(records)
    model_positions = {unit.position for unit in adapter.units if unit.channel == claude_code.MODEL_CHANNEL}
    cases: dict[str, str] = {}
    unclassified: list[str] = []
    units: list[SourceUnit] = []
    for record in records:
        found = candidate(record)
        if found is None:
            continue
        rows = snapshot.rows.get(record["uuid"], [])
        case = journal_case(rows, is_mail(found.content))
        cases[record["uuid"]] = case
        if case == USER_CASE:
            unit = user_unit(found, rows[0], snapshot, unclassified)
            if unit is not None:
                units.append(claude_code.replying(unit, record, indexed, model_positions))
        elif case not in MAIL_CASES:
            unclassified.append(record["uuid"])
    source = SourceRead(
        adapter.source_system,
        adapter.container_kind,
        adapter.content_hash,
        tuple(units),
        tuple(dict.fromkeys(unclassified)),
        adapter.directories,
    )
    return Repair(source, cases, snapshot.sha256)


def repair_in_scope(transcript: Path, snapshot_path: Path) -> Repair:
    if not snapshot_path.is_file():
        raise SourceError(
            f"no journal snapshot at {snapshot_path}; take one with python -m tools.orca_journal_snapshot first"
        )
    return repair(transcript, snapshot_path)
