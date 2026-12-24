import dataclasses
import uuid
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from vartari.store.chain import ChainEntry, EventKind, Verdict, check_target, erased_records, retracted_records
from vartari.store.ntriples import is_iri_term, node_of, parse_ntriples


class RecordState(StrEnum):
    PENDING = "pending"
    REJECTED = "rejected"
    ACCEPTED = "accepted"
    HELD_FOR_REINGESTION = "held_for_reingestion"
    PENDING_REVERIFICATION = "pending_reverification"
    RETRACTED = "retracted"
    ERASED = "erased"


@dataclass(frozen=True)
class DerivedState:
    state: RecordState
    accepted_at: str | None = None


@dataclass(frozen=True)
class TrackedState:
    kind: EventKind
    derived: DerivedState
    refs: tuple[str, ...] = ()


Dependents = Mapping[str, Iterable[str]]
BodyReader = Callable[[str], bytes | None]
NO_DEPENDENTS: Dependents = MappingProxyType({})
GATED_KINDS = frozenset({EventKind.LAYER1_UNIT, EventKind.ANNOTATION, EventKind.ONTOLOGY_ASSERTION})
FINAL_STATES = frozenset({RecordState.RETRACTED, RecordState.ERASED})
UNRELIABLE_STATES = FINAL_STATES | {RecordState.PENDING_REVERIFICATION}
SEARCHABLE_STATES = frozenset({RecordState.ACCEPTED})
LAYER1_STATE_BY_VERDICT = {
    Verdict.ACCEPTED: RecordState.ACCEPTED,
    Verdict.REJECTED: RecordState.HELD_FOR_REINGESTION,
    Verdict.TIMEOUT: RecordState.HELD_FOR_REINGESTION,
    Verdict.DEFERRED: RecordState.PENDING,
}
RECORD_STATE_BY_VERDICT = {
    Verdict.ACCEPTED: RecordState.ACCEPTED,
    Verdict.REJECTED: RecordState.REJECTED,
    Verdict.TIMEOUT: RecordState.PENDING,
    Verdict.DEFERRED: RecordState.PENDING,
}


def checked_state(kind: EventKind, check: ChainEntry) -> DerivedState:
    table = LAYER1_STATE_BY_VERDICT if kind is EventKind.LAYER1_UNIT else RECORD_STATE_BY_VERDICT
    state = table[Verdict(check.verdict)]
    return DerivedState(state=state, accepted_at=check.at if state is RecordState.ACCEPTED else None)


def touched_records(entry: ChainEntry) -> tuple[str, ...]:
    if entry.kind in GATED_KINDS:
        return (entry.record_iri,)
    if entry.kind is EventKind.CHECK_RESULT:
        return (check_target(entry),)
    if describes_a_copy(entry):
        return (entry.refs[0],)
    if entry.kind is EventKind.RETRACTION:
        return retracted_records(entry)
    if entry.kind is EventKind.ERASURE:
        return erased_records(entry)
    return ()


def with_state(tracked: TrackedState, state: RecordState) -> TrackedState:
    return dataclasses.replace(tracked, derived=dataclasses.replace(tracked.derived, state=state))


def depends_on_unreliable(tracked: TrackedState, known: Mapping[str, TrackedState]) -> bool:
    return any(ref in known and known[ref].derived.state in UNRELIABLE_STATES for ref in tracked.refs)


def reverified(tracked: TrackedState, known: Mapping[str, TrackedState]) -> TrackedState:
    if tracked.derived.state is RecordState.ACCEPTED and depends_on_unreliable(tracked, known):
        return with_state(tracked, RecordState.PENDING_REVERIFICATION)
    return tracked


def copy_description_iri(unit_iri: str) -> str:
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'{unit_iri}#description')}"


def describes_a_copy(entry: ChainEntry) -> bool:
    return (
        entry.kind is EventKind.UNIT_DESCRIPTION
        and len(entry.refs) == 1
        and entry.record_iri == copy_description_iri(entry.refs[0])
    )


def described(known: Mapping[str, TrackedState], entry: ChainEntry) -> dict[str, TrackedState]:
    unit = entry.refs[0]
    tracked = known.get(unit)
    if tracked is None or tracked.kind is not EventKind.LAYER1_UNIT or tracked.derived.state is not RecordState.PENDING:
        return {}
    return {unit: dataclasses.replace(tracked, derived=DerivedState(RecordState.ACCEPTED, accepted_at=entry.at))}


def cascade(
    known: Mapping[str, TrackedState], changes: dict[str, TrackedState], dependents: Dependents
) -> dict[str, TrackedState]:
    pending = list(changes)
    while pending:
        record_iri = pending.pop()
        for dependent in dependents.get(record_iri, ()):
            tracked = changes.get(dependent, known.get(dependent))
            if tracked is None or tracked.derived.state is not RecordState.ACCEPTED:
                continue
            changes[dependent] = with_state(tracked, RecordState.PENDING_REVERIFICATION)
            pending.append(dependent)
    return changes


def advance(
    known: Mapping[str, TrackedState], entry: ChainEntry, dependents: Dependents = NO_DEPENDENTS
) -> dict[str, TrackedState]:
    if entry.kind in GATED_KINDS:
        if entry.record_iri in known:
            return {}
        return {
            entry.record_iri: TrackedState(
                kind=entry.kind, derived=DerivedState(state=RecordState.PENDING), refs=tuple(entry.refs)
            )
        }
    if entry.kind is EventKind.CHECK_RESULT:
        target = check_target(entry)
        tracked = known.get(target)
        if tracked is None or tracked.derived.state in FINAL_STATES:
            return {}
        checked = dataclasses.replace(tracked, derived=checked_state(tracked.kind, entry))
        return {target: reverified(checked, known)}
    if describes_a_copy(entry):
        return described(known, entry)
    if entry.kind is EventKind.RETRACTION:
        retracted = {
            target: with_state(known[target], RecordState.RETRACTED)
            for target in retracted_records(entry)
            if target in known and known[target].derived.state is not RecordState.ERASED
        }
        return cascade(known, retracted, dependents)
    if entry.kind is EventKind.ERASURE:
        erased = {
            target: with_state(known[target], RecordState.ERASED) for target in erased_records(entry) if target in known
        }
        return cascade(known, erased, dependents)
    return {}


def entry_dependencies(entry: ChainEntry, body: bytes | None, tracked: Container[str]) -> tuple[str, ...]:
    refs = tuple(entry.refs)
    if entry.kind is not EventKind.ANNOTATION or body is None:
        return refs
    try:
        triples = parse_ntriples(body)
    except ValueError:
        return refs
    stated = (node_of(obj) for _, _, obj in triples if is_iri_term(obj))
    return tuple(dict.fromkeys((*refs, *(iri for iri in stated if iri != entry.record_iri and iri in tracked))))


def body_of(entry: ChainEntry, content: BodyReader | None) -> bytes | None:
    return None if content is None or entry.content_sha256 is None else content(entry.content_sha256)


def derive_tracked(entries: Iterable[ChainEntry], content: BodyReader | None = None) -> dict[str, TrackedState]:
    tracked: dict[str, TrackedState] = {}
    dependents: dict[str, list[str]] = {}
    for entry in entries:
        if entry.kind in GATED_KINDS and entry.record_iri not in tracked:
            entry = dataclasses.replace(entry, refs=entry_dependencies(entry, body_of(entry, content), tracked))
            for ref in entry.refs:
                dependents.setdefault(ref, []).append(entry.record_iri)
        tracked.update(advance(tracked, entry, dependents))
    return tracked


def derive_states(entries: Iterable[ChainEntry], content: BodyReader | None = None) -> dict[str, DerivedState]:
    return {record_iri: tracked.derived for record_iri, tracked in derive_tracked(entries, content).items()}
