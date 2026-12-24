import functools
import hashlib
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import rdflib
from rdflib import RDF, RDFS, BNode, Literal, URIRef
from rdflib.namespace import PROV, SKOS, XSD

from vartari import read
from vartari.adapters import SnapshotUse
from vartari.kernel.batch import split_records
from vartari.kernel.gate import BatchOutcome, Candidate, Kernel, new_record_iri, ntriples_text, shacl_violations
from vartari.kernel.index_view import TermCodec
from vartari.kernel.out_of_graph import Violation
from vartari.kernel.shacl_warm import full_validation
from vartari.kernel.tbox import AS, OM, tbox_facts
from vartari.ontology import tbox_graph
from vartari.read import Answers
from vartari.store.chain import ChainEntry, EventKind, Verdict, VerifyResult
from vartari.store.index import IndexFactory
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import RecordState
from vartari.store.store import Store, local_now
from vartari.trash import TrashMover, system_trash

STORE_ENV = "VARTARI_STORE"
STORE_USER_IRI = "urn:vartari:agent:user"
SESSION_IRI_PREFIX = "urn:vartari:session:"
REPOSITORY_DIGEST_LENGTH = 16
SESSION_ID_SAFE = "-._~:+"
SOURCE_SYSTEM = "vartari propose_records"
SESSION_CONTAINER = "session"
UNRECORDED = "unrecorded"
USER_LABEL = "the user"
DEFAULT_LIMIT = 10


@dataclass(frozen=True)
class ChannelPattern:
    channel: URIRef
    form: URIRef
    activity_class: URIRef | None
    activity_name: URIRef | None


CHANNELS = {
    "model": ChannelPattern(OM.modelChannel, OM.modelOutputForm, OM.ModelCall, OM.modelName),
    "tool": ChannelPattern(OM.externalChannel, OM.toolOutputForm, OM.ToolExecution, OM.toolName),
    "user": ChannelPattern(OM.userChannel, OM.typedForm, None, None),
}


@dataclass(frozen=True)
class Session:
    iri: str
    label: str


@dataclass(frozen=True)
class ProposeResult:
    outcome: BatchOutcome
    session: Session | None = None

    @property
    def verdict(self) -> Verdict:
        return self.outcome.verdict

    @property
    def records(self) -> tuple[str, ...]:
        return tuple(outcome.record_iri for outcome in self.outcome.outcomes)

    def to_json(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "verdict": str(self.verdict),
            "retry": self.outcome.retry,
            "records": list(self.records),
            "rejected": list(self.outcome.rejected),
            "reasons": [
                {
                    "record": outcome.record_iri,
                    "check": violation.check,
                    "detail": violation.detail,
                    "focus": violation.focus,
                }
                for outcome in self.outcome.outcomes
                for violation in outcome.violations
            ],
            "deferred_reasons": sorted(
                {reason for outcome in self.outcome.outcomes for reason in outcome.deferred_reasons}
            ),
        }
        if self.session is not None:
            payload["session"] = self.session.iri
        return payload


class StoreNotNamedError(ValueError):
    pass


def resolve_store(option: str | None, environ: Mapping[str, str]) -> Path:
    named = option or environ.get(STORE_ENV)
    if not named:
        raise StoreNotNamedError(f"no store named: give --store or set ${STORE_ENV}")
    return Path(named).expanduser()


def repository_root(directory: Path) -> Path:
    try:
        completed = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False
        )
    except OSError:
        return directory.resolve()
    top_level = completed.stdout.strip()
    return Path(top_level).resolve() if completed.returncode == 0 and top_level else directory.resolve()


def session_prefix(root: Path) -> str:
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:REPOSITORY_DIGEST_LENGTH]
    return f"{SESSION_IRI_PREFIX}{digest}:"


def session_of(root: Path, session_id: str) -> Session:
    return Session(f"{session_prefix(root)}{quote(session_id, safe=SESSION_ID_SAFE)}", f"{root} {session_id}")


@functools.cache
def index_factory() -> IndexFactory:
    return functools.partial(SqliteIndex.open, closure_schema=tbox_facts(tbox_graph()).closure_schema)


def open_store(root: Path, kernel: Kernel | None = None, trash: TrashMover = system_trash) -> Store:
    factory = index_factory() if kernel is None else kernel.index_factory
    return Store.open(root, STORE_USER_IRI, index_factory=factory, trash=trash)


def sha256_address(text: str) -> Literal:
    return Literal(f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()}")


@dataclass(frozen=True)
class Container:
    kind: str = SESSION_CONTAINER
    identifier: str | None = None
    source_system: str = SOURCE_SYSTEM
    content_hash: str | None = None


SESSION = Container()


def add_snapshot_use(graph: rdflib.Graph, ingestion: URIRef, used: SnapshotUse) -> None:
    snapshot = BNode()
    graph.add((ingestion, PROV.used, snapshot))
    graph.add((snapshot, RDF.type, PROV.Entity))
    graph.add((snapshot, OM.contentAddress, Literal(used.content_address)))
    graph.add((snapshot, OM.containerContentHash, Literal(used.container_content_hash)))
    graph.add((snapshot, OM.sourceMessageId, Literal(used.message_id)))
    graph.add((snapshot, OM.submissionOrigin, Literal(used.origin)))
    if used.source_kind is not None:
        graph.add((snapshot, OM.submissionSourceKind, Literal(used.source_kind)))


def text_unit_graph(
    text: str,
    channel: str,
    session: Session,
    unit_iri: str,
    root: Path,
    now: str,
    responds_to: str | None = None,
    observed: str | None = None,
    container_of: Container = SESSION,
    position: str | None = None,
    activity_name: str | None = None,
    replies_to: str | None = None,
    informed_tool: str | None = None,
    used_snapshot: SnapshotUse | None = None,
) -> rdflib.Graph:
    pattern = CHANNELS[channel]
    observed_at = Literal(observed or now, datatype=XSD.dateTime)
    graph = rdflib.Graph()
    unit = URIRef(unit_iri)
    ingestion = URIRef(new_record_iri())
    session_node = URIRef(session.iri)
    discourse = BNode()
    coordinates = BNode()
    container = BNode()
    address = sha256_address(text)
    time = Literal(now, datatype=XSD.dateTime)
    location = Literal(str(root))
    graph.add((session_node, RDF.type, PROV.Activity))
    graph.add((session_node, SKOS.prefLabel, Literal(session.label)))
    graph.add((ingestion, RDF.type, OM.Ingestion))
    graph.add((ingestion, PROV.wasInformedBy, session_node))
    for record in (unit, discourse):
        graph.add((record, OM.channel, pattern.channel))
        graph.add((record, OM.contentAddress, address))
        graph.add((record, OM.ingestionTime, time))
        graph.add((record, OM.originalLocation, location))
        graph.add((record, PROV.wasGeneratedBy, ingestion))
    graph.add((discourse, RDF.type, OM.DiscourseRecord))
    graph.add((unit, RDF.type, OM.DiscourseUnit))
    if responds_to is None:
        graph.add((unit, OM.form, pattern.form))
    else:
        graph.add((unit, OM.form, OM.confirmationActForm))
        graph.add((unit, OM.respondsTo, URIRef(responds_to)))
    if replies_to is not None:
        graph.add((unit, AS.inReplyTo, URIRef(replies_to)))
    if used_snapshot is not None:
        add_snapshot_use(graph, ingestion, used_snapshot)
    graph.add((unit, OM.observationTime, observed_at))
    graph.add((unit, OM.inDiscourseRecord, discourse))
    graph.add((unit, OM.sourceCoordinates, coordinates))
    graph.add((coordinates, OM.sourceSystem, Literal(container_of.source_system)))
    graph.add((coordinates, OM.container, container))
    graph.add((coordinates, OM.positionInContainer, Literal(position or observed or now)))
    container_hash = address if container_of.content_hash is None else Literal(container_of.content_hash)
    graph.add((coordinates, OM.containerContentHash, container_hash))
    graph.add((container, OM.containerKind, Literal(container_of.kind)))
    graph.add((container, OM.containerIdentifier, Literal(container_of.identifier or session.iri)))
    if pattern.activity_class is None:
        agent = URIRef(STORE_USER_IRI)
        graph.add((unit, PROV.wasAttributedTo, agent))
        graph.add((agent, RDF.type, OM.Agent))
        graph.add((agent, RDFS.label, Literal(USER_LABEL)))
        graph.add((agent, OM.agentKind, OM.humanUser))
    else:
        activity = BNode()
        graph.add((unit, OM.recordOf, activity))
        graph.add((activity, RDF.type, pattern.activity_class))
        graph.add((activity, pattern.activity_name, Literal(activity_name or UNRECORDED)))
        if informed_tool is not None:
            execution = BNode()
            graph.add((execution, RDF.type, OM.ToolExecution))
            graph.add((execution, OM.toolName, Literal(informed_tool)))
            graph.add((execution, PROV.wasInformedBy, activity))
    return graph


def text_candidate(text: str, unit_iri: str, graph: rdflib.Graph) -> Candidate:
    return Candidate(
        EventKind.LAYER1_UNIT,
        text.encode("utf-8"),
        record_iri=unit_iri,
        description=ntriples_text(graph).encode("utf-8"),
    )


def propose_text(
    kernel: Kernel,
    store: Store,
    text: str,
    channel: str,
    root: Path,
    session_id: str,
    responds_to: str | None = None,
) -> ProposeResult:
    session = session_of(root, session_id)
    unit_iri = kernel.mint()
    graph = text_unit_graph(text, channel, session, unit_iri, root, local_now(), responds_to)
    return ProposeResult(kernel.propose_batch(store, (text_candidate(text, unit_iri, graph),)), session)


def propose_turtle(kernel: Kernel, store: Store, data: str | bytes) -> ProposeResult:
    candidates = [
        Candidate(record.kind, record.body, record_iri=record.record_iri)
        for record in split_records(data, kernel.facts)
    ]
    return ProposeResult(kernel.propose_batch(store, candidates))


def unit_text(store: Store, record_iri: str) -> str | None:
    return read.stored_text(store, record_iri)


def search(
    store: Store, query: str, limit: int = DEFAULT_LIMIT, repository: Path | None = None
) -> list[dict[str, object]]:
    prefix = None if repository is None else session_prefix(repository_root(repository))
    hits = store.lexical(query, limit, session_prefix=prefix)
    states = store.states()
    erased = {iri for iri, derived in states.items() if derived.state is RecordState.ERASED}
    return [
        {
            "iri": iri,
            "state": str(states[iri].state),
            "accepted_at": states[iri].accepted_at,
            "text": unit_text(store, iri),
            "neighbours": [node for node in store.neighbourhood(iri) if node not in erased],
        }
        for iri in hits
    ]


@dataclass(frozen=True)
class ValidationResult:
    conforms: bool
    violations: list[Violation]
    accepted_triples: int

    def to_json(self) -> dict[str, object]:
        return {
            "conforms": self.conforms,
            "accepted_triples": self.accepted_triples,
            "violations": [
                {"check": violation.check, "focus": violation.focus, "detail": violation.detail}
                for violation in self.violations
            ],
        }


def accepted_view(store: Store) -> rdflib.Graph:
    codec = TermCodec()
    graph = rdflib.Graph()
    for triple in store.accepted_triples():
        graph.add(codec.triple(triple))
    return graph


def validate(kernel: Kernel, store: Store) -> ValidationResult:
    view = accepted_view(store)
    accepted = len(view)
    view += kernel.tbox
    conforms, report = full_validation(view, kernel.shapes, inplace=True)
    return ValidationResult(conforms, shacl_violations(report, kernel.shapes), accepted)


def query_answers(kernel: Kernel, store: Store, sparql: str) -> Answers:
    return read.query_answers(kernel, store, sparql)


def query_answers_each(kernel: Kernel, store: Store, sparqls: Iterable[str]) -> list[Answers]:
    return read.query_answers_each(kernel, store, sparqls)


def compile_read_view(kernel: Kernel, store: Store) -> None:
    read.compile_read_view(kernel, store)


def entry_json(entry: ChainEntry) -> dict[str, object]:
    return {
        "seq": entry.seq,
        "kind": str(entry.kind),
        "record_iri": entry.record_iri,
        "at": entry.at,
        "content_sha256": entry.content_sha256,
        "refs": list(entry.refs),
        "ontology_sha256": entry.ontology_sha256,
        "verdict": None if entry.verdict is None else str(entry.verdict),
        "erased": list(entry.erased),
        "reason": None if entry.reason is None else str(entry.reason),
        "previous_hash": entry.previous_hash,
        "hash": entry.hash,
    }


def verify_json(result: VerifyResult) -> dict[str, object]:
    return {"ok": result.ok, "first_bad_seq": result.first_bad_seq, "reason": result.reason}


def concerns(entry: ChainEntry, iri: str) -> bool:
    return entry.record_iri == iri or iri in entry.refs


@dataclass(frozen=True)
class HeldUnit:
    iri: str
    content_sha256: str | None
    accepted_in: str | None


def held_units(store: Store) -> list[HeldUnit]:
    states = store.states()
    layer1 = [entry for entry in store.entries() if entry.kind is EventKind.LAYER1_UNIT]
    accepted_in: dict[str, str] = {}
    for entry in layer1:
        if entry.content_sha256 is not None and states[entry.record_iri].state is RecordState.ACCEPTED:
            accepted_in.setdefault(entry.content_sha256, entry.record_iri)
    return [
        HeldUnit(entry.record_iri, entry.content_sha256, accepted_in.get(entry.content_sha256 or ""))
        for entry in layer1
        if states[entry.record_iri].state is RecordState.HELD_FOR_REINGESTION
    ]


def audit(store: Store, iri: str | None = None) -> dict[str, object]:
    entries: Sequence[ChainEntry] = store.entries()
    states = store.states()
    if iri is not None:
        entries = [entry for entry in entries if concerns(entry, iri)]
        states = {key: value for key, value in states.items() if key == iri}
    verified = store.verify()
    return {
        "entries": [entry_json(entry) for entry in entries],
        "states": {key: {"state": str(value.state), "accepted_at": value.accepted_at} for key, value in states.items()},
        "verify": verify_json(verified),
    }
