import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

import rdflib
from rdflib import Literal, URIRef
from rdflib.compare import isomorphic

from vartari import journal
from vartari.api import (
    CHANNELS,
    Container,
    ValidationResult,
    compile_read_view,
    held_units,
    query_answers,
    query_answers_each,
    session_of,
    text_candidate,
    text_unit_graph,
    unit_text,
    validate,
)
from vartari.engine_version import engine_sha256
from vartari.journal import TEXT, TURTLE, Staged
from vartari.kernel.batch import BatchShapeError, UnrelatedCandidateError, parsed_turtle, split_records
from vartari.kernel.gate import BatchOutcome, Candidate, Kernel, new_record_iri
from vartari.kernel.hermit_client import HermitServerError
from vartari.kernel.index_view import TermCodec, delta_graph
from vartari.kernel.tbox import TboxFacts
from vartari.store.chain import Verdict
from vartari.store.states import RecordState
from vartari.store.store import DuplicateRecordError, Store, UnknownRecordError, local_now

DEFAULT_COMPILE_LIMIT_S = 60.0
CHECKPOINT_SYSTEM = "vartari checkpoint"
CHECKPOINT_CONTAINER = "checkpoint"
CHECKPOINT_CHANNEL = "model"
IRI_SHAPE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`]+$")
SPARQL_STRING_UNSAFE = re.compile(r"[\"\\\n\r]")
VALIDATION_RECORD = "validation.json"
ACT_NAME = re.compile(r"^[A-Z][A-Za-z]*$")
ANNOTATION_PREFIXES = """@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""
ANNOTATION_TEMPLATE = """<{record}> a om:DiscourseAnnotation ;
    om:annotates <{unit}> ;
    om:dialogueAct [ a om:{act} ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;
    om:contentAddress "sha256:{reading}" ;
    om:ingestionTime "{now}"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "{model}" ] .
"""
FULL = "full"
INCREMENTAL = "incremental"
USER_UNITS_PREFIXES = "PREFIX om: <https://w3id.org/vartari/ontology#> PREFIX prov: <http://www.w3.org/ns/prov#> "
USER_UNITS_PATTERN = "?unit om:channel om:userChannel . "
SESSION_PATTERN = (
    "?unit om:sourceCoordinates ?coordinates . ?coordinates om:container ?container . "
    "?container om:containerIdentifier ?identifier . FILTER(?identifier IN ({session}, {session_iri})) "
)
USER_UNIT_FILTERS = {
    "total": "",
    "no_annotation": "FILTER NOT EXISTS { ?annotation om:annotates ?unit } ",
    "no_derived_assertion": "FILTER NOT EXISTS { ?assertion a om:Assertion ; prov:wasDerivedFrom ?unit } ",
}


class NoteError(ValueError):
    pass


@dataclass(frozen=True)
class Block:
    entries: tuple[Staged, ...]
    verdict: str
    records: tuple[str, ...]
    reasons: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {"verdict": self.verdict, "records": list(self.records), "reasons": list(self.reasons)}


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


@dataclass(frozen=True)
class CheckpointResult:
    blocks: tuple[Block, ...]
    written: Block | None
    verify_before: dict[str, object]
    verify: dict[str, object]
    validation: Validation | None
    journal: tuple[Staged, ...]
    user_units: dict[str, object] | None = None

    @property
    def braked(self) -> bool:
        return (
            not self.verify_before["ok"]
            or not self.verify["ok"]
            or (self.validation is not None and not self.validation.conforms)
        )

    @property
    def compiled(self) -> bool:
        written = () if self.written is None else (self.written,)
        return all(block.verdict == str(Verdict.ACCEPTED) for block in (*self.blocks, *written))

    @property
    def checkpoint(self) -> str | None:
        if self.written is None or self.written.verdict != str(Verdict.ACCEPTED):
            return None
        return self.written.records[0]

    def to_json(self) -> dict[str, object]:
        return {
            "blocks": [block.to_json() for block in self.blocks],
            "checkpoint": self.checkpoint,
            "checkpoint_block": None if self.written is None else self.written.to_json(),
            "verify": self.verify,
            "validate": None if self.validation is None else self.validation.to_json(),
            "journal": [entry.to_json() for entry in self.journal],
            "brake": self.braked,
            "user_units": self.user_units,
        }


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


def unstage_entry(store_path: Path, iri: str) -> Path:
    require_iri(iri)
    entry = next((staged for staged in journal.staged_entries(store_path) if staged.iri == iri), None)
    if entry is None:
        raise NoteError(f"no staged entry has the IRI {iri}")
    try:
        return journal.discard(store_path, entry)
    except FileExistsError as error:
        raise NoteError(
            f"{journal.DISCARDED_DIR}/{entry.name} already exists; the entry stays staged and nothing was moved"
        ) from error


def _annotation_turtle(unit: str, acts: Sequence[str], model: str) -> str:
    require_iri(unit)
    if not acts:
        raise NoteError("an annotation needs at least one --act")
    for act in acts:
        if not ACT_NAME.match(act):
            raise NoteError(f"not a communicative-function class name: {act!r}")
    if not model.strip() or SPARQL_STRING_UNSAFE.search(model):
        raise NoteError(f"not a model name: {model!r}")
    now = local_now()
    blocks = [
        ANNOTATION_TEMPLATE.format(
            record=new_record_iri(),
            unit=unit,
            act=act,
            reading=hashlib.sha256(f"{act} {unit}".encode()).hexdigest(),
            now=now,
            model=model,
        )
        for act in acts
    ]
    return ANNOTATION_PREFIXES + "".join(blocks)


def note_annotations(
    store_path: Path, unit: str, acts: Sequence[str], model: str, facts: TboxFacts
) -> tuple[Staged, tuple[str, ...]]:
    return note_turtle(store_path, _annotation_turtle(unit, acts, model), facts)


def turtle_records(kernel: Kernel, entry: Staged) -> tuple[str, ...]:
    try:
        return tuple(record.record_iri for record in split_records(entry.body, kernel.facts))
    except BatchShapeError:
        return ()


def entry_records(kernel: Kernel, entry: Staged) -> tuple[str, ...]:
    return (entry.iri,) if entry.kind == TEXT else turtle_records(kernel, entry)


def _renamed(data: str, old: str, new: str) -> str:
    graph = parsed_turtle(data)
    if URIRef(old) not in graph.all_nodes():
        return data
    renamed = rdflib.Graph()
    for prefix, namespace in graph.namespaces():
        renamed.bind(prefix, namespace)
    names = {URIRef(old): URIRef(new)}
    for subject, predicate, value in graph:
        renamed.add((names.get(subject, subject), predicate, names.get(value, value)))
    return renamed.serialize(format="turtle")


def remint(entries: list[Staged], old: str, new: str) -> list[Staged]:
    rewritten = []
    for entry in entries:
        changed = replace(
            entry,
            iri=new if entry.iri == old else entry.iri,
            responds_to=new if entry.responds_to == old else entry.responds_to,
            body=_renamed(entry.body, old, new) if entry.kind == TURTLE else entry.body,
        )
        rewritten.append(changed)
    return rewritten


def _stored_as_staged(kernel: Kernel, store: Store, entry: Staged, record_iri: str) -> bool:
    recorded = store.record_entry(record_iri)
    content = None if recorded is None or recorded.content_sha256 is None else store.content(recorded.content_sha256)
    if content is None:
        return False
    if entry.kind == TEXT:
        return content == entry.body.encode("utf-8")
    [staged] = [record for record in split_records(entry.body, kernel.facts) if record.record_iri == record_iri]
    return isomorphic(delta_graph(content, TermCodec()), delta_graph(staged.body, TermCodec()))


def _restatements(
    kernel: Kernel, store: Store, entry: Staged, records: Sequence[str], accepted: Sequence[str]
) -> tuple[str, ...]:
    changed = [record for record in accepted if not _stored_as_staged(kernel, store, entry, record)]
    if changed:
        return tuple(f"{record} is already accepted with other content" for record in changed)
    if len(accepted) == len(records):
        return ()
    return tuple(f"{record} is already accepted, and the block holds other records that are not" for record in accepted)


def settled(kernel: Kernel, store: Store, store_path: Path, entries: list[Staged]) -> tuple[list[Staged], list[Block]]:
    pending = list(entries)
    refused = []
    for entry in entries:
        records = entry_records(kernel, entry)
        known = [record for record in records if store.record_entry(record) is not None]
        accepted = [record for record in known if store.state(record).state is RecordState.ACCEPTED]
        if accepted:
            pending = [item for item in pending if item.name != entry.name]
            reasons = _restatements(kernel, store, entry, records, accepted)
            if reasons:
                refused.append(Block((entry,), str(Verdict.REJECTED), (), reasons))
            else:
                journal.remove(store_path, entry)
            continue
        for record in known:
            pending = remint(pending, record, new_record_iri())
    for entry in pending:
        journal.update(store_path, entry)
    return pending, refused


def text_blocks(entries: Sequence[Staged]) -> list[tuple[Staged, ...]]:
    sessions: dict[tuple[str | None, str | None], list[Staged]] = {}
    for entry in entries:
        if entry.kind == TEXT:
            sessions.setdefault((entry.root, entry.session), []).append(entry)
    return [tuple(group) for group in sessions.values()]


def candidate_of(kernel: Kernel, entry: Staged, now: str) -> Sequence[Candidate]:
    if entry.kind == TURTLE:
        return [
            Candidate(record.kind, record.body, record_iri=record.record_iri)
            for record in split_records(entry.body, kernel.facts)
        ]
    root = Path(entry.root or ".")
    graph = text_unit_graph(
        entry.body,
        entry.channel or CHECKPOINT_CHANNEL,
        session_of(root, entry.session or entry.observed_at),
        entry.iri,
        root,
        now,
        entry.responds_to,
        observed=entry.observed_at,
    )
    return [text_candidate(entry.body, entry.iri, graph)]


def compile_block(kernel: Kernel, store: Store, entries: tuple[Staged, ...]) -> Block:
    now = local_now()
    try:
        candidates = [candidate for entry in entries for candidate in candidate_of(kernel, entry, now)]
        outcome = kernel.propose_batch(store, candidates)
    except (BatchShapeError, UnrelatedCandidateError) as error:
        return Block(entries, str(Verdict.REJECTED), (), (str(error),))
    except (DuplicateRecordError, UnknownRecordError, HermitServerError) as error:
        return Block(entries, str(Verdict.REJECTED), (), (f"{type(error).__name__}: {error}",))
    records = tuple(item.record_iri for item in outcome.outcomes)
    return Block(entries, str(outcome.verdict), records, outcome_reasons(kernel, outcome))


def outcome_reasons(kernel: Kernel, outcome: BatchOutcome) -> tuple[str, ...]:
    reasons = tuple(
        f"{item.record_iri} {violation.check}: {violation.detail}"
        for item in outcome.outcomes
        for violation in item.violations
    ) + tuple(sorted({reason for item in outcome.outcomes for reason in item.deferred_reasons}))
    if outcome.verdict is Verdict.TIMEOUT and not reasons:
        return (f"timeout after {kernel.time_limit_s} s",)
    return reasons


def compile_staged(kernel: Kernel, store: Store, store_path: Path) -> list[Block]:
    pending, refused = settled(kernel, store, store_path, journal.staged_entries(store_path))
    units = text_blocks(pending)
    turtles = [(entry,) for entry in pending if entry.kind == TURTLE]
    blocks = refused + [compile_block(kernel, store, block) for block in (*units, *turtles)]
    for block in blocks:
        for entry in block.entries:
            if block.verdict == str(Verdict.ACCEPTED):
                journal.remove(store_path, entry)
            else:
                journal.update(store_path, replace(entry, reasons=block.reasons))
    return blocks


def write_checkpoint(kernel: Kernel, store: Store, label: str, body: str, root: Path, session_id: str) -> Block:
    unit_iri = kernel.mint()
    container = Container(CHECKPOINT_CONTAINER, label, CHECKPOINT_SYSTEM)
    graph = text_unit_graph(
        body, CHECKPOINT_CHANNEL, session_of(root, session_id), unit_iri, root, local_now(), container_of=container
    )
    outcome = kernel.propose_batch(store, (text_candidate(body, unit_iri, graph),))
    return Block((), str(outcome.verdict), (unit_iri,), outcome_reasons(kernel, outcome))


def verified(store: Store) -> dict[str, object]:
    result = store.verify()
    return {"ok": result.ok, "first_bad_seq": result.first_bad_seq, "reason": result.reason}


def _user_unit_query(name: str, session: str | None, root: Path) -> str:
    scope = ""
    if session is not None:
        session_iri = session_of(root, session).iri
        scope = SESSION_PATTERN.format(session=Literal(session).n3(), session_iri=Literal(session_iri).n3())
    return f"{USER_UNITS_PREFIXES}SELECT ?unit WHERE {{ {USER_UNITS_PATTERN}{scope}{USER_UNIT_FILTERS[name]}}}"


def _user_units(kernel: Kernel, store: Store, root: Path, sessions: Sequence[str] | None) -> dict[str, object]:
    scopes = (None, *(sessions or ()))
    asked = [(scope, name) for scope in scopes for name in USER_UNIT_FILTERS]
    found = query_answers_each(kernel, store, (_user_unit_query(name, scope, root) for scope, name in asked))
    counted: dict[str | None, dict[str, int]] = {scope: {} for scope in scopes}
    for (scope, name), answers in zip(asked, found, strict=True):
        counted[scope][name] = len(answers.rows)
    totals: dict[str, object] = dict(counted[None])
    if sessions is not None:
        totals["sessions"] = [{"container_identifier": session, **counted[session]} for session in sessions]
    return totals


def checkpoint(
    kernel: Kernel,
    store: Store,
    store_path: Path,
    label: str,
    body: str | None,
    root: Path,
    session_id: str,
    limit_s: float = DEFAULT_COMPILE_LIMIT_S,
    sessions: Sequence[str] | None = None,
) -> CheckpointResult:
    before = verified(store)
    if not before["ok"]:
        return CheckpointResult((), None, before, before, None, tuple(journal.staged_entries(store_path)))
    with kernel.time_limit(limit_s):
        blocks = compile_staged(kernel, store, store_path)
        written = None if body is None else write_checkpoint(kernel, store, label, body, root, session_id)
    validation = validated(kernel, store, store_path)
    compile_read_view(kernel, store)
    return CheckpointResult(
        tuple(blocks),
        written,
        before,
        verified(store),
        validation,
        tuple(journal.staged_entries(store_path)),
        _user_units(kernel, store, root, sessions),
    )


def checkpoint_query(label: str) -> str:
    if SPARQL_STRING_UNSAFE.search(label):
        raise NoteError(f"a label may not contain quotes, backslashes or line breaks: {label!r}")
    return (
        "PREFIX om: <https://w3id.org/vartari/ontology#> "
        "SELECT ?unit WHERE { ?unit om:sourceCoordinates ?coordinates . "
        f'?coordinates om:sourceSystem "{CHECKPOINT_SYSTEM}" ; om:container ?container . '
        f'?container om:containerKind "{CHECKPOINT_CONTAINER}" ; om:containerIdentifier "{label}" . }}'
    )


def resume(kernel: Kernel, store: Store, store_path: Path, label: str, limit: int | None = None) -> dict[str, object]:
    rows = query_answers(kernel, store, checkpoint_query(label)).rows
    units = sorted(
        (str(row["unit"]) for row in rows),
        key=lambda iri: store.record_entry(iri).seq,  # type: ignore[union-attr]
        reverse=True,
    )
    held = sorted(unit.iri for unit in held_units(store) if unit.accepted_in is None)
    return {
        "label": label,
        "checkpoints": [
            {"unit": iri, "accepted_at": store.state(iri).accepted_at, "text": unit_text(store, iri)}
            for iri in units[:limit]
        ],
        "journal": [entry.to_json() for entry in journal.staged_entries(store_path)],
        "held": held,
    }
