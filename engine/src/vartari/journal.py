import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

JOURNAL_DIR = "journal"
DISCARDED_DIR = "discarded"
TEXT = "text"
TURTLE = "turtle"
SUFFIX = ".json"
PRIVATE_DIR_MODE = 0o700


@dataclass(frozen=True)
class Staged:
    iri: str
    kind: str
    observed_at: str
    body: str
    channel: str | None = None
    session: str | None = None
    root: str | None = None
    responds_to: str | None = None
    reasons: tuple[str, ...] = field(default=())
    name: str = ""

    def to_json(self) -> dict[str, object]:
        payload = asdict(self)
        payload.pop("name")
        payload["reasons"] = list(self.reasons)
        return payload


def journal_dir(store: Path) -> Path:
    return store / JOURNAL_DIR


def discarded_dir(store: Path) -> Path:
    return store / DISCARDED_DIR


def private_dir(store: Path, directory: Path) -> Path:
    store.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
    directory.mkdir(mode=PRIVATE_DIR_MODE, exist_ok=True)
    return directory


def stage(store: Path, staged: Staged) -> Staged:
    directory = private_dir(store, journal_dir(store))
    named = replace(staged, name=f"{staged.observed_at}-{staged.iri.rsplit(':', 1)[-1]}{SUFFIX}")
    write_entry(directory, named)
    return named


def atomic_json(path: Path, payload: Mapping[str, object]) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_entry(directory: Path, staged: Staged) -> None:
    atomic_json(directory / staged.name, staged.to_json())


def entry_of(path: Path) -> Staged:
    payload: Mapping[str, object] = json.loads(path.read_text(encoding="utf-8"))
    fields = {key: value for key, value in payload.items() if key != "reasons"}
    return Staged(**fields, reasons=tuple(payload.get("reasons") or ()), name=path.name)  # type: ignore[arg-type]


def staged_entries(store: Path) -> list[Staged]:
    directory = journal_dir(store)
    if not directory.is_dir():
        return []
    return [entry_of(path) for path in sorted(directory.glob(f"*{SUFFIX}"))]


def update(store: Path, staged: Staged) -> None:
    write_entry(journal_dir(store), staged)


def remove(store: Path, staged: Staged) -> None:
    (journal_dir(store) / staged.name).unlink(missing_ok=True)


def discard(store: Path, staged: Staged) -> Path:
    source = journal_dir(store) / staged.name
    directory = private_dir(store, discarded_dir(store))
    destination = directory / staged.name
    os.link(source, destination)
    source.unlink()
    return destination
