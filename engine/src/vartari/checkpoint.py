import json
from dataclasses import dataclass
from pathlib import Path

from vartari import journal
from vartari.api import (
    ValidationResult,
    validate,
)
from vartari.engine_version import engine_sha256
from vartari.kernel.gate import Kernel
from vartari.store.store import Store, local_now

VALIDATION_RECORD = "validation.json"
FULL = "full"
INCREMENTAL = "incremental"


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
