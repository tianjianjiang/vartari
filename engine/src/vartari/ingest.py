import json
import uuid
from dataclasses import dataclass
from pathlib import Path

from vartari.adapters import SourceError, SourceRead, SourceUnit
from vartari.api import Container, session_of, text_unit_graph
from vartari.kernel.gate import RECORD_IRI_PREFIX, append_copy, ntriples_text
from vartari.kernel.tbox import OM
from vartari.store.store import Store

TARGETLESS_FORMS = frozenset({str(OM.confirmationActForm)})


@dataclass(frozen=True)
class Ingested:
    staged: tuple[str, ...]
    unclassified: tuple[str, ...]
    container_hash: str

    def to_json(self) -> dict[str, object]:
        return {
            "staged": list(self.staged),
            "unclassified": list(self.unclassified),
            "container_hash": self.container_hash,
        }


def position_iri(source: SourceRead, container_id: str, position: str) -> str:
    coordinates = json.dumps([source.source_system, container_id, position])
    return f"{RECORD_IRI_PREFIX}{uuid.uuid5(uuid.NAMESPACE_URL, coordinates)}"


def unit_iri(source: SourceRead, unit: SourceUnit) -> str:
    return position_iri(source, unit.container_id, unit.position)


def reply_iri(source: SourceRead, unit: SourceUnit) -> str | None:
    return None if unit.replies_to is None else position_iri(source, unit.container_id, unit.replies_to)


def description(source: SourceRead, unit: SourceUnit, root: Path, now: str) -> bytes | None:
    if unit.form in TARGETLESS_FORMS:
        return None
    graph = text_unit_graph(
        unit.text,
        unit.channel,
        session_of(root, unit.container_id),
        unit_iri(source, unit),
        root,
        now,
        observed=unit.observed_at,
        container_of=Container(
            unit.container_kind or source.container_kind,
            unit.container_id,
            source.source_system,
            unit.container_hash or source.content_hash,
        ),
        position=unit.position,
        activity_name=unit.activity,
        replies_to=reply_iri(source, unit),
        informed_tool=unit.informed_tool,
        used_snapshot=unit.snapshot,
    )
    return ntriples_text(graph).encode("utf-8")


def text_bytes(unit: SourceUnit) -> bytes:
    try:
        return unit.text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise SourceError(f"the text of {unit.position} is not UTF-8: {error}") from error


def copied(store: Store, source: SourceRead, unit: SourceUnit, root: Path, now: str) -> str | None:
    record_iri = unit_iri(source, unit)
    if store.record_entry(record_iri) is not None:
        return None
    append_copy(store, record_iri, text_bytes(unit), description(source, unit, root, now), now)
    return record_iri


def write_source(store: Store, source: SourceRead, root: Path) -> Ingested:
    with store.batch():
        now = store.clock()
        written = [copied(store, source, unit, root, now) for unit in source.units]
    return Ingested(
        tuple(record_iri for record_iri in written if record_iri is not None), source.unclassified, source.content_hash
    )
