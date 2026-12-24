import functools
import hashlib
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol, Self

import rdflib
from rdflib import OWL, RDF, XSD, BNode, Literal, URIRef
from rdflib.namespace import SH
from rdflib.term import Node

from vartari.hashing import sha256_hex
from vartari.kernel.batch import require_shared, shareable_nodes
from vartari.kernel.classifier import classify_delta, work_bound_reasons
from vartari.kernel.deadline import Deadline
from vartari.kernel.hermit_client import OUTCOME_CONSISTENT, DlResult, HermitClient, write_sorted_nt
from vartari.kernel.index_view import TermCodec, delta_graph, novel_triples, view_graph
from vartari.kernel.out_of_graph import (
    DL_LEVEL,
    FILL_IN,
    NOT_NTRIPLES,
    SHACL,
    Violation,
    fill_in_values,
    kernel_generated_violations,
    quote_texts,
    quote_violations,
    record_identity_violations,
)
from vartari.kernel.report import check_result_body, suspected_fill_in_body
from vartari.kernel.scopes import (
    CLOSURE_INDEX_SCOPE,
    KHOP_SCOPE,
    READ_PATH_SCOPE,
    CheckScope,
    ClosureContext,
    Scope,
    ScopeRequest,
    build_scope,
)
from vartari.kernel.shacl_warm import GateResult, WarmShaclGate
from vartari.kernel.tbox import OM, TboxFacts, tbox_facts
from vartari.kernel.write_profile import profile_violations
from vartari.ontology import (
    ONTOLOGY_DIR,
    RULES_NAME,
    SHAPES_NAME,
    ontology_bytes,
    ontology_hash_of,
    parsed_into,
    tbox_of,
)
from vartari.store.chain import ChainEntry, ErasureReason, EventKind, Verdict, check_result_draft
from vartari.store.closure import ClosureChange, ClosureLookup, IdentityClosure
from vartari.store.index import IndexFactory
from vartari.store.ledger import ErasureReceipt
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import GATED_KINDS, RecordState, copy_description_iri
from vartari.store.store import Store, canonical_graph_body, prepared_body

DEFAULT_TIME_LIMIT_S = 2.0
DEFAULT_SCOPE = KHOP_SCOPE
SCOPE_NAMES = (KHOP_SCOPE, READ_PATH_SCOPE, CLOSURE_INDEX_SCOPE)
DL_MODE = "whole"
SHACL_LEVEL = 0
CANDIDATE_LEVEL = 1
SCOPE_LEVEL = 2
RECORD_IRI_PREFIX = "urn:uuid:"


class KernelError(ValueError):
    pass


class RefusedKindError(KernelError):
    pass


class DlChecker(Protocol):
    def check(self, body: str, timeout_s: float) -> DlResult: ...

    def close(self) -> None: ...


class HermitDl:
    def __init__(self, client: HermitClient) -> None:
        self.client = client

    def check(self, body: str, timeout_s: float) -> DlResult:
        return self.client.check_body(body, DL_MODE, timeout_s=timeout_s)

    def close(self) -> None:
        self.client.close()


@dataclass(frozen=True)
class Candidate:
    kind: EventKind
    body: bytes
    refs: tuple[str, ...] = ()
    origin_location: str | None = None
    record_iri: str | None = None
    description: bytes | None = None
    retry_of: str | None = None


@dataclass(frozen=True)
class Extracted:
    affected: frozenset[rdflib.term.Node]
    scope: Scope
    change: ClosureChange
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CheckOutcome:
    record_iri: str
    verdict: Verdict
    state: RecordState
    ontology_sha256: str
    scope: str
    level: int | None
    violations: tuple[Violation, ...]
    deferred_reasons: tuple[str, ...]
    check_entry: ChainEntry
    elapsed_ms: dict[str, float] = field(default_factory=dict)
    fill_in_iri: str | None = None


@dataclass(frozen=True)
class BatchOutcome:
    verdict: Verdict
    outcomes: tuple[CheckOutcome, ...]

    @property
    def rejected(self) -> tuple[str, ...]:
        return tuple(outcome.record_iri for outcome in self.outcomes if outcome.violations)

    @property
    def retry(self) -> bool:
        return self.verdict is Verdict.TIMEOUT


@dataclass
class Verdicts:
    verdict: Verdict = Verdict.ACCEPTED
    level: int | None = None
    violations: list[Violation] = field(default_factory=list)
    reasons: tuple[str, ...] = ()

    def reject(self, level: int | None, violations: Sequence[Violation]) -> None:
        self.verdict = Verdict.REJECTED
        self.level = level
        self.violations.extend(violations)

    def time_out(self, level: int) -> None:
        self.verdict = Verdict.TIMEOUT
        self.level = level

    def defer(self, reasons: tuple[str, ...]) -> None:
        self.verdict = Verdict.DEFERRED
        self.reasons = reasons


def new_record_iri() -> str:
    return f"{RECORD_IRI_PREFIX}{uuid.uuid4()}"


def ntriples_text(graph: rdflib.Graph) -> str:
    text = graph.serialize(format="nt", encoding="utf-8").decode("utf-8")
    return "".join(f"{line}\n" for line in sorted(line for line in text.splitlines() if line.strip()))


def without_ontology_headers(graph: rdflib.Graph) -> rdflib.Graph:
    copy = rdflib.Graph()
    headers = set(graph.subjects(RDF.type, OWL.Ontology))
    for triple in graph:
        if triple[0] not in headers:
            copy.add(triple)
    return copy


def millisecond_time(term: Node) -> Node:
    if not isinstance(term, Literal) or term.datatype != XSD.dateTime or not isinstance(term.value, datetime):
        return term
    return Literal(term.value.isoformat(timespec="milliseconds"), datatype=XSD.dateTime, normalize=False)


def dl_input(graph: rdflib.Graph) -> rdflib.Graph:
    copy = rdflib.Graph()
    for subject, predicate, value in without_ontology_headers(graph):
        copy.add((subject, predicate, millisecond_time(value)))
    return copy


def owning_shape(shapes: rdflib.Graph, shape: rdflib.term.Node | None) -> str:
    seen: set[rdflib.term.Node] = set()
    while isinstance(shape, BNode) and shape not in seen:
        seen.add(shape)
        shape = next(iter(shapes.subjects(None, shape)), None)
    return str(shape).rsplit("#", 1)[-1] if isinstance(shape, URIRef) else "(anonymous shape)"


def shacl_violations(report: rdflib.Graph, shapes: rdflib.Graph) -> list[Violation]:
    violations = []
    for result in report.objects(None, SH.result):
        shape = report.value(result, SH.sourceShape)
        component = report.value(result, SH.sourceConstraintComponent)
        path = report.value(result, SH.resultPath)
        focus = report.value(result, SH.focusNode)
        messages = " | ".join(sorted(str(message) for message in report.objects(result, SH.resultMessage)))
        owner = owning_shape(shapes, shape)
        detail = f"{owner} {path or '-'} {str(component).rsplit('#', 1)[-1]} {messages}".strip()
        violations.append(Violation(SHACL, detail, None if focus is None else str(focus)))
    return sorted(violations, key=lambda violation: (violation.focus or "", violation.detail))


def timed(elapsed: dict[str, float], name: str, started: int) -> None:
    elapsed[name] = (time.perf_counter_ns() - started) / 1_000_000


class Kernel:
    def __init__(
        self,
        ontology_sha256: str,
        tbox: rdflib.Graph,
        shapes: rdflib.Graph,
        rules: rdflib.Graph,
        scope: CheckScope,
        gate: WarmShaclGate,
        facts: TboxFacts,
        dl: DlChecker,
        owns_dl: bool,
        time_limit_s: float,
        clock: Callable[[], float],
        work_bound: int | None,
        workspace: tempfile.TemporaryDirectory[str] | None,
    ) -> None:
        self._ontology_sha256 = ontology_sha256
        self._tbox = tbox
        self._shapes = shapes
        self._rules = rules
        self._scope = scope
        self._gate = gate
        self._facts = facts
        self._dl = dl
        self._owns_dl = owns_dl
        self._time_limit_s = time_limit_s
        self._clock = clock
        self._work_bound = work_bound
        self._workspace = workspace

    @property
    def ontology_sha256(self) -> str:
        return self._ontology_sha256

    @property
    def tbox(self) -> rdflib.Graph:
        return self._tbox

    @property
    def shapes(self) -> rdflib.Graph:
        return self._shapes

    @property
    def rules(self) -> rdflib.Graph:
        return self._rules

    @property
    def facts(self) -> TboxFacts:
        return self._facts

    @property
    def time_limit_s(self) -> float:
        return self._time_limit_s

    @contextmanager
    def time_limit(self, seconds: float) -> Iterator[None]:
        kept = self._time_limit_s
        self._time_limit_s = seconds
        try:
            yield
        finally:
            self._time_limit_s = kept

    @classmethod
    def open(
        cls,
        ontology_dir: Path = ONTOLOGY_DIR,
        *,
        scope: str = DEFAULT_SCOPE,
        time_limit_s: float = DEFAULT_TIME_LIMIT_S,
        dl: DlChecker | None = None,
        clock: Callable[[], float] = time.monotonic,
        work_bound: int | None = None,
    ) -> Self:
        *tbox_parts, shapes_bytes, rules_bytes = ontology_bytes(ontology_dir)
        tbox = tbox_of(tbox_parts)
        shapes = parsed_into(rdflib.Graph(), SHAPES_NAME, shapes_bytes)
        rules = parsed_into(rdflib.Graph(), RULES_NAME, rules_bytes)
        facts = tbox_facts(tbox)
        gate = WarmShaclGate(shapes, tbox)
        check_scope = build_scope(scope, gate.read_paths, tbox, facts.terms)
        workspace = None
        owns_dl = dl is None
        if dl is None:
            workspace = tempfile.TemporaryDirectory(prefix="vartari-kernel-")
            tbox_nt = write_sorted_nt(tbox, Path(workspace.name) / "tbox.nt")
            dl = HermitDl(HermitClient(tbox_nt, time_limit_s))
        return cls(
            ontology_hash_of((*tbox_parts, shapes_bytes, rules_bytes)),
            tbox,
            shapes,
            rules,
            check_scope,
            gate,
            facts,
            dl,
            owns_dl,
            time_limit_s,
            clock,
            work_bound,
            workspace,
        )

    def close(self) -> None:
        if self._owns_dl:
            self._dl.close()
        if self._workspace is not None:
            self._workspace.cleanup()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def index_factory(self) -> IndexFactory:
        return functools.partial(SqliteIndex.open, closure_schema=self._facts.closure_schema)

    def mint(self) -> str:
        return new_record_iri()

    def deadline(self) -> Deadline:
        return Deadline(self._time_limit_s, self._clock)

    @contextmanager
    def closure_view(
        self, store: Store, closure_records: Sequence[str]
    ) -> Iterator[tuple[ClosureLookup, ClosureChange]]:
        if not self._scope.uses_closure:
            yield IdentityClosure(), ClosureChange()
            return
        with store._tentative_closure(closure_records) as tentative:
            yield tentative

    def extract(
        self, store: Store, delta: rdflib.Graph, closure_records: Sequence[str] = (), codec: TermCodec | None = None
    ) -> Extracted:
        codec = TermCodec() if codec is None else codec
        novel = novel_triples(delta, view_graph(store, delta, codec, self._tbox))
        with self.closure_view(store, closure_records) as (lookup, change):
            source = view_graph(store, delta, codec, self._tbox)
            affected = frozenset(self._gate.affected_nodes(novel, source) | set(delta.subjects()))
            closure = ClosureContext(lookup, change, codec) if self._scope.uses_closure else None
            scope = self._scope.extract(ScopeRequest(source, novel, affected, closure))
        return Extracted(affected, scope, change, work_bound_reasons(change, self._work_bound))

    def validate_shapes(self, extracted: Extracted, deadline: Deadline | None = None) -> GateResult:
        stop = None if deadline is None else deadline.expired
        return self._gate.check(extracted.affected, data=extracted.scope.graph, should_stop=stop)

    def reason(self, graph: rdflib.Graph, deadline: Deadline | None = None) -> DlResult:
        timeout_s = self._time_limit_s if deadline is None else deadline.remaining_s()
        if timeout_s <= 0:
            return DlResult(consistent=None, timed_out=True)
        return self._dl.check(ntriples_text(dl_input(graph)), timeout_s)

    def classify(self, store: Store, delta: rdflib.Graph, codec: TermCodec) -> tuple[str, ...]:
        return classify_delta(delta, self._facts, view_graph(store, delta, codec, self._tbox))

    def in_graph(
        self,
        store: Store,
        delta: rdflib.Graph,
        closure_records: Sequence[str],
        codec: TermCodec,
        deadline: Deadline,
        verdicts: Verdicts,
        elapsed: dict[str, float],
    ) -> None:
        started = time.perf_counter_ns()
        reasons = self.classify(store, delta, codec)
        timed(elapsed, "classify", started)
        if reasons:
            verdicts.defer(reasons)
            return
        started = time.perf_counter_ns()
        extracted = self.extract(store, delta, closure_records, codec)
        timed(elapsed, "extract_scope", started)
        if extracted.reasons:
            verdicts.defer(extracted.reasons)
            return
        if deadline.expired():
            verdicts.time_out(SHACL_LEVEL)
            return
        started = time.perf_counter_ns()
        shacl = self.validate_shapes(extracted, deadline)
        timed(elapsed, "shacl", started)
        if shacl.timed_out or deadline.expired():
            verdicts.time_out(SHACL_LEVEL)
            return
        if not shacl.conforms:
            verdicts.reject(SHACL_LEVEL, shacl_violations(shacl.report, self._shapes))
            return
        for level, graph in ((CANDIDATE_LEVEL, delta), (SCOPE_LEVEL, extracted.scope.dl_graph())):
            started = time.perf_counter_ns()
            result = self.reason(graph, deadline)
            timed(elapsed, f"dl_level_{level}", started)
            if result.timed_out or deadline.expired():
                verdicts.time_out(level)
                return
            if result.outcome != OUTCOME_CONSISTENT:
                verdicts.reject(level, [Violation(DL_LEVEL.format(level=level), f"HermiT: {result.outcome}")])
                return

    def previous_version(self, store: Store, delta: rdflib.Graph, retry_of: str | None) -> str | None:
        if retry_of is not None:
            return retry_of
        previous = sorted(str(obj) for obj in delta.objects(None, OM.previousVersion) if isinstance(obj, URIRef))
        return previous[0] if previous else None

    def stored_graph(self, store: Store, record_iri: str) -> rdflib.Graph:
        entry = store.record_entry(record_iri)
        content = None if entry is None or entry.content_sha256 is None else store.content(entry.content_sha256)
        if content is None or entry is None or entry.kind is EventKind.LAYER1_UNIT:
            return rdflib.Graph()
        return delta_graph(content, TermCodec())

    def fill_in(self, store: Store, delta: rdflib.Graph, retry_of: str | None) -> list[str]:
        previous = self.previous_version(store, delta, retry_of)
        if previous is None:
            return []
        texts = quote_texts(delta, store, OM.contentQuote)
        return fill_in_values(delta, self.stored_graph(store, previous), texts)

    def out_of_graph(self, store: Store, written: "Written", source: rdflib.Graph) -> list[Violation]:
        if written.problem is not None:
            return [Violation(NOT_NTRIPLES, written.problem.split(":")[0])]
        graph_entry = written.graph_entry
        content = None if graph_entry.content_sha256 is None else store.content(graph_entry.content_sha256)
        return [
            *kernel_generated_violations(written.delta, self._facts),
            *record_identity_violations(written.delta, self._facts, written.record_iri),
            *quote_violations(written.delta, store),
            *profile_violations(
                written.delta,
                source,
                content if content is not None and graph_entry.kind is not EventKind.LAYER1_UNIT else b"",
                graph_entry.record_iri,
                self._facts.functional_properties,
            ),
        ]

    def finish(
        self,
        store: Store,
        written: "Written",
        verdicts: Verdicts,
        violations: Sequence[Violation],
        elapsed: dict[str, float],
    ) -> CheckOutcome:
        check_iri = self.mint()
        body = check_result_body(
            check_iri,
            written.record_iri,
            verdicts.verdict,
            self._ontology_sha256,
            store.clock(),
            verdicts.level,
            written.raw_sha256,
        )
        prepared = prepared_body(EventKind.CHECK_RESULT, check_iri, body)
        draft = check_result_draft(
            check_iri,
            written.record_iri,
            verdicts.verdict,
            self._ontology_sha256,
            store.clock(),
            None if prepared is None else sha256_hex(prepared),
        )
        entry = store._write(draft, prepared, None, required=(written.record_iri,))
        return CheckOutcome(
            record_iri=written.record_iri,
            verdict=verdicts.verdict,
            state=store.state(written.record_iri).state,
            ontology_sha256=self._ontology_sha256,
            scope=self._scope.name,
            level=verdicts.level,
            violations=tuple(violations),
            deferred_reasons=verdicts.reasons,
            check_entry=entry,
            elapsed_ms=elapsed,
            fill_in_iri=written.fill_in_iri,
        )

    def retract(
        self, store: Store, record_iris: Iterable[str], authorized_by: str | None, attributed_to: str | None
    ) -> ChainEntry:
        return store._retract(record_iris, authorized_by, attributed_to)

    def erase(
        self,
        store: Store,
        record_iris: Iterable[str],
        reason: ErasureReason,
        authorized_by: str | None,
        attributed_to: str | None,
    ) -> ErasureReceipt:
        return store._erase(record_iris, reason, authorized_by, attributed_to)

    def propose(self, store: Store, candidate: Candidate) -> CheckOutcome:
        return self.propose_batch(store, (candidate,)).outcomes[0]

    def propose_batch(self, store: Store, candidates: Sequence[Candidate]) -> BatchOutcome:
        require_proposable(candidates)
        named = [
            (self.mint() if candidate.record_iri is None else candidate.record_iri, candidate)
            for candidate in candidates
        ]
        require_shared(
            [(record_iri, shareable_nodes(graph_bytes_of(candidate), self._facts)) for record_iri, candidate in named]
        )
        deadline = self.deadline()
        elapsed: dict[str, float] = {}
        codec = TermCodec()
        with store.batch():
            batch_records = frozenset(record_iri for record_iri, _ in named)
            written = [
                self.write_candidate(store, record_iri, candidate, codec, batch_records - {record_iri})
                for record_iri, candidate in named
            ]
            verdicts, own = self.batch_verdicts(store, written, codec, deadline, elapsed)
            outcomes = tuple(self.finish(store, item, verdicts, own[id(item)], elapsed) for item in written)
        return BatchOutcome(verdicts.verdict, outcomes)

    def batch_verdicts(
        self,
        store: Store,
        written: Sequence["Written"],
        codec: TermCodec,
        deadline: Deadline,
        elapsed: dict[str, float],
    ) -> tuple[Verdicts, dict[int, list[Violation]]]:
        union = rdflib.Graph()
        for item in written:
            union += item.delta
        verdicts = Verdicts()
        started = time.perf_counter_ns()
        source = view_graph(store, union, codec, self._tbox)
        own = {id(item): self.candidate_violations(store, item, source) for item in written}
        timed(elapsed, "out_of_graph", started)
        if any(own.values()):
            verdicts.reject(None, [violation for found in own.values() for violation in found])
            return verdicts, own
        self.in_graph(store, union, [item.record_iri for item in written], codec, deadline, verdicts, elapsed)
        return verdicts, attributed(written, verdicts.violations)

    def write_candidate(
        self,
        store: Store,
        record_iri: str,
        candidate: Candidate,
        codec: TermCodec,
        batch_records: frozenset[str],
    ) -> "Written":
        graph_bytes = graph_bytes_of(candidate)
        unit_body = candidate.body if candidate.kind is EventKind.LAYER1_UNIT else None
        try:
            if graph_bytes is not None:
                canonical_graph_body(record_iri, graph_bytes)
        except ValueError as error:
            entry = store._append(
                candidate.kind, record_iri, unit_body, candidate.refs, origin_location=candidate.origin_location
            )
            raw_sha256 = hashlib.sha256(graph_bytes or b"").hexdigest()
            return Written(record_iri, candidate, entry, rdflib.Graph(), str(error), raw_sha256)
        tracked = store._append(
            candidate.kind,
            record_iri,
            unit_body if candidate.kind is EventKind.LAYER1_UNIT else graph_bytes,
            dependencies(store, candidate.refs, graph_bytes, codec, batch_records),
            origin_location=candidate.origin_location,
        )
        graph_entry = tracked
        if candidate.kind is EventKind.LAYER1_UNIT and graph_bytes is not None:
            graph_entry = store._append(EventKind.UNIT_DESCRIPTION, self.mint(), graph_bytes, (record_iri,))
        content = None if graph_entry.content_sha256 is None else store.content(graph_entry.content_sha256)
        delta = (
            rdflib.Graph()
            if content is None or graph_entry.kind is EventKind.LAYER1_UNIT
            else delta_graph(content, codec)
        )
        return Written(record_iri, candidate, graph_entry, delta)

    def candidate_violations(self, store: Store, written: "Written", source: rdflib.Graph) -> list[Violation]:
        violations = self.out_of_graph(store, written, source)
        if violations:
            return violations
        flagged = self.fill_in(store, written.delta, written.candidate.retry_of)
        if not flagged:
            return []
        written.fill_in_iri = self.mint()
        store._append(
            EventKind.SUSPECTED_FILL_IN,
            written.fill_in_iri,
            suspected_fill_in_body(
                written.fill_in_iri, written.record_iri, flagged, self._ontology_sha256, store.clock()
            ),
            (written.record_iri,),
        )
        return [Violation(FILL_IN, f"value {value!r} is not in a content quote") for value in flagged]


@dataclass
class Written:
    record_iri: str
    candidate: Candidate
    graph_entry: ChainEntry
    delta: rdflib.Graph
    problem: str | None = None
    raw_sha256: str | None = None
    fill_in_iri: str | None = None


def require_proposable(candidates: Sequence[Candidate]) -> None:
    if not candidates:
        raise KernelError("a batch needs at least one candidate")
    for candidate in candidates:
        if candidate.kind not in GATED_KINDS:
            raise RefusedKindError(f"{candidate.kind} records are written by the kernel or the store, not proposed")


def append_copy(store: Store, record_iri: str, text: bytes, description: bytes | None, at: str) -> None:
    store._append(EventKind.LAYER1_UNIT, record_iri, text, at=at)
    if description is not None:
        store._append(EventKind.UNIT_DESCRIPTION, copy_description_iri(record_iri), description, (record_iri,), at=at)


def graph_bytes_of(candidate: Candidate) -> bytes | None:
    return candidate.description if candidate.kind is EventKind.LAYER1_UNIT else candidate.body


def dependencies(
    store: Store,
    refs: Sequence[str],
    graph_bytes: bytes | None,
    codec: TermCodec,
    batch_records: frozenset[str],
) -> tuple[str, ...]:
    if graph_bytes is None:
        return tuple(refs)
    referenced = {str(obj) for obj in delta_graph(graph_bytes, codec).objects() if isinstance(obj, URIRef)}
    records = [
        iri
        for iri in sorted(referenced)
        if iri not in refs and (iri in batch_records or store.record_entry(iri) is not None)
    ]
    return (*refs, *records)


def attributed(written: Sequence[Written], violations: Sequence[Violation]) -> dict[int, list[Violation]]:
    owned = {id(item): {item.record_iri, *(str(node) for node in item.delta.subjects())} for item in written}
    found: dict[int, list[Violation]] = {id(item): [] for item in written}
    for violation in violations:
        owners = [key for key, subjects in owned.items() if violation.focus in subjects]
        for key in owners or list(found):
            found[key].append(violation)
    return found
