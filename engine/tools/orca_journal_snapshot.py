import argparse
import contextlib
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

from vartari.adapters import claude_code
from vartari.orca_repair import content_hash, transcript_records

DEFAULT_DATABASE = Path.home() / "Library/Application Support/orca/agent-session-domain.db"
CURRENT_ROWS = (
    "select message_id, payload_json, json_extract(admission_body_json, '$.typedBy.by') "
    "from journal_submission_attempts where current = 1"
)
PROVIDER = "claude"
BY_UUID = "uuid"
BY_SOURCE_UUID = "source_uuid"
EXIT_OK = 0
EXIT_REFUSED = 2


def join_index(records: list[dict]) -> dict[str, tuple[str, str]]:
    index = {}
    for record in records:
        attachment = record.get("attachment")
        if record.get("type") == "attachment" and isinstance(attachment, dict):
            if attachment.get("type") == claude_code.QUEUED_COMMAND and isinstance(attachment.get("source_uuid"), str):
                index[attachment["source_uuid"]] = (record["uuid"], BY_SOURCE_UUID)
        elif record.get("type") == "user" and isinstance(record.get("uuid"), str):
            index[record["uuid"]] = (record["uuid"], BY_UUID)
    return index


def read_only(database: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{quote(str(database.absolute()))}?mode=ro", uri=True)


def journal_rows(database: Path) -> list[tuple[str, dict, str | None]]:
    if not database.is_file():
        raise FileNotFoundError(f"no Orca database at {database}")
    with contextlib.closing(read_only(database)) as connection:
        fetched = connection.execute(CURRENT_ROWS).fetchall()
    return [(message_id, json.loads(payload), typed_by) for message_id, payload, typed_by in fetched]


def snapshot_row(
    message_id: str, payload: dict, typed_by: str | None, session: str, index: dict[str, tuple[str, str]]
) -> dict | None:
    parts = str(payload.get("providerItemId") or "").split(":")
    if len(parts) != 3 or parts[0] != PROVIDER or parts[1] != session or parts[2] not in index:
        return None
    record_uuid, joined_via = index[parts[2]]
    source = payload.get("source")
    return {
        "message_id": message_id,
        "origin": payload.get("origin"),
        "source_kind": source.get("kind") if isinstance(source, dict) else None,
        "typed_by": typed_by,
        "record_uuid": record_uuid,
        "joined_via": joined_via,
    }


def take_snapshot(transcript: Path, database: Path, destination: Path) -> None:
    if destination.exists():
        raise FileExistsError(f"the snapshot {destination} exists; it is never overwritten")
    complete = claude_code.complete_lines(transcript)
    session = transcript.stem
    index = join_index(transcript_records(complete))
    rows = [
        snapshot_row(message_id, payload, typed_by, session, index)
        for message_id, payload, typed_by in journal_rows(database)
    ]
    taken = {
        "transcript": {"session_id": session, "sha256": content_hash(complete)},
        "rows": sorted(
            (row for row in rows if row is not None), key=lambda row: (row["record_uuid"], row["message_id"])
        ),
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as written:
        written.write(json.dumps(taken, indent=1, sort_keys=True) + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.orca_journal_snapshot",
        description="Snapshot, read-only, the rows of Orca's submission journal that join a Claude Code transcript.",
    )
    parser.add_argument("--transcript", type=Path, required=True, help="session transcript written by an Orca chat")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE, help="Orca database, opened read-only")
    parser.add_argument("--snapshot", type=Path, required=True, help="snapshot file to write; never overwritten")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        take_snapshot(args.transcript, args.database, args.snapshot)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return EXIT_REFUSED
    print(json.dumps({"snapshot": str(args.snapshot.absolute())}))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
