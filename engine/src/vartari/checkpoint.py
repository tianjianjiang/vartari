import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from vartari import journal
from vartari.api import (
    CHANNELS,
    ValidationResult,
    validate,
)
from vartari.engine_version import engine_sha256
from vartari.journal import TEXT, TURTLE, Staged
from vartari.kernel.batch import split_records
from vartari.kernel.gate import Kernel, new_record_iri
from vartari.kernel.tbox import TboxFacts
from vartari.store.store import Store, local_now

IRI_SHAPE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`]+$")
VALIDATION_RECORD = "validation.json"
FULL = "full"
INCREMENTAL = "incremental"


class NoteError(ValueError):
    pass


@dataclass(frozen=True)
class Validation:
    mode: str
    conforms: bool
    result: ValidationResult | None = None
    since_seq: int | None = None

    def to_json(self) -> dict[str, object]:
        payload: dict[str, object] = {"mode": self.mode, "conforms": self.conforms}
        if self.result is not None:
            payload.update(self.result.to_json())
        if self.since_seq is not None:
            payload["full_validation_seq"] = self.since_seq
        return payload


def validation_record(store_path: Path) -> dict[str, object] | None:
    path = store_path / VALIDATION_RECORD
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _record_validation(store_path: Path, ontology_sha256: str, store: Store, result: ValidationResult) -> None:
    seq, tip_hash = store.tip()
    payload = {
        "ontology_sha256": ontology_sha256,
        "engine_sha256": engine_sha256(),
        "conforms": result.conforms,
        "seq": seq,
        "hash": tip_hash,
        "at": local_now(),
    }
    journal.atomic_json(store_path / VALIDATION_RECORD, payload)


def on_chain(store: Store, record: dict[str, object]) -> bool:
    seq = record.get("seq")
    return isinstance(seq, int) and store.hash_at(seq) == record.get("hash")


def validate_and_record(kernel: Kernel, store: Store, store_path: Path) -> ValidationResult:
    result = validate(kernel, store)
    _record_validation(store_path, kernel.ontology_sha256, store, result)
    return result


def validated(kernel: Kernel, store: Store, store_path: Path) -> Validation:
    record = validation_record(store_path)
    if (
        record is not None
        and record.get("ontology_sha256") == kernel.ontology_sha256
        and record.get("engine_sha256") == engine_sha256()
        and record.get("conforms")
        and on_chain(store, record)
    ):
        return Validation(INCREMENTAL, True, since_seq=int(record.get("seq", 0)))
    result = validate_and_record(kernel, store, store_path)
    return Validation(FULL, result.conforms, result)


def require_iri(value: str) -> None:
    if not IRI_SHAPE.match(value):
        raise NoteError(f"not an IRI: {value!r}")


def require_zoned_time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise NoteError(f"not an ISO 8601 time: {value!r}") from error
    offset = parsed.utcoffset()
    if offset is None:
        raise NoteError(f"an observation time needs a time zone offset: {value!r}")
    if offset % timedelta(minutes=1) or abs(offset) > timedelta(hours=14):
        raise NoteError(f"a time zone offset is hours and minutes, at most 14:00: {value!r}")
    return parsed.isoformat()


def note_text(
    store_path: Path,
    text: str,
    channel: str,
    root: Path,
    session_id: str,
    responds_to: str | None = None,
    observed_at: str | None = None,
) -> Staged:
    if channel not in CHANNELS:
        raise NoteError(f"unknown channel {channel!r}")
    if not text.strip():
        raise NoteError("an empty text is not a unit")
    if responds_to is not None:
        require_iri(responds_to)
    staged = Staged(
        iri=new_record_iri(),
        kind=TEXT,
        observed_at=local_now() if observed_at is None else require_zoned_time(observed_at),
        body=text,
        channel=channel,
        session=session_id,
        root=str(root),
        responds_to=responds_to,
    )
    return journal.stage(store_path, staged)


def note_turtle(store_path: Path, data: str, facts: TboxFacts) -> tuple[Staged, tuple[str, ...]]:
    records = tuple(record.record_iri for record in split_records(data, facts))
    staged = Staged(iri=new_record_iri(), kind=TURTLE, observed_at=local_now(), body=data)
    return journal.stage(store_path, staged), records
