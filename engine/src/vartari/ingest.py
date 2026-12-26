import json
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from vartari.adapters import SourceRead, SourceUnit
from vartari.api import Container, session_of, text_unit_graph
from vartari.kernel.gate import RECORD_IRI_PREFIX, append_copy, ntriples_text
from vartari.kernel.tbox import OM
from vartari.scalar_text import scalar_value_text
from vartari.store.store import Store

TARGETLESS_FORMS = frozenset({str(OM.confirmationActForm)})


@dataclass(frozen=True)
class Ingested:
    staged: tuple[str, ...]
    unclassified: tuple[str, ...]
    container_hash: str
    replaced: tuple[dict[str, object], ...] = ()

    def to_json(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "staged": list(self.staged),
            "unclassified": list(self.unclassified),
            "container_hash": self.container_hash,
        }
        if self.replaced:
            payload["replaced"] = list(self.replaced)
        return payload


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


def replacements(source: SourceRead) -> tuple[dict[str, object], ...]:
    counted = [(unit, scalar_value_text(unit.text)[1]) for unit in source.units]
    return tuple(
        {"position": unit.position, "record": unit_iri(source, unit), "code_points": count}
        for unit, count in counted
        if count
    )


def scalar_unit(unit: SourceUnit) -> SourceUnit:
    return replace(unit, text=scalar_value_text(unit.text)[0])


def copied(store: Store, source: SourceRead, unit: SourceUnit, root: Path, now: str) -> str | None:
    record_iri = unit_iri(source, unit)
    if store.record_entry(record_iri) is not None:
        return None
    append_copy(store, record_iri, unit.text.encode("utf-8"), description(source, unit, root, now), now)
    return record_iri


def write_source(store: Store, source: SourceRead, root: Path) -> Ingested:
    with store.batch():
        now = store.clock()
        written = [copied(store, source, scalar_unit(unit), root, now) for unit in source.units]
    return Ingested(
        tuple(record_iri for record_iri in written if record_iri is not None),
        source.unclassified,
        source.content_hash,
        replacements(source),
    )
