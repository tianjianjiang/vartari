import contextlib
import dataclasses
import fcntl
import json
import os
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import rdflib
import rdflib.exceptions

from vartari.hashing import sha256_hex
from vartari.journal import SUFFIX, TURTLE, discarded_dir, journal_dir
from vartari.store.chain import (
    ChainEntry,
    EntryDraft,
    ErasureReason,
    EventKind,
    VerifyResult,
    chain_iri_problems,
    described_unit,
    erased_records,
    is_iri,
    transition_refs,
    validate_draft,
)
from vartari.store.closure import ClosureChange, ClosureLookup
from vartari.store.index import Index, IndexFactory
from vartari.store.ledger import (
    LEDGER_NAME,
    ChainTip,
    ErasureReceipt,
    Ledger,
    MalformedRowError,
    OriginLocation,
)
from vartari.store.ntriples import Triple, parse_ntriples, skolemised, statement_of
from vartari.store.quotes import passage_windows, record_texts, shares_window
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import FINAL_STATES, SEARCHABLE_STATES, DerivedState, RecordState, derive_states
from vartari.trash import TrashError, TrashMover, system_trash

CONFIRMATION_ACT_KIND = EventKind.LAYER1_UNIT
TRANSITION_IRI_PREFIX = "urn:uuid:"
DEFAULT_BUSY_TIMEOUT_MS = 2000
LOCK_NAME = "ledger.lock"
READ_CACHE_PREFIX = "read-cache."
READ_CACHE_KEY = f"{READ_CACHE_PREFIX}key"
TEMPORARY_PATTERN = "*.tmp"
LOCK_FILE_MODE = 0o600
STORE_FOLDER_MODE = 0o700

ContentRead = Callable[[str], bytes | None]


class StoreError(ValueError):
    pass


class TransitionRefusedError(StoreError):
    pass


class ErasureRefusedError(TransitionRefusedError):
    pass


class RetractionRefusedError(TransitionRefusedError):
    pass


class DuplicateRecordError(StoreError):
    pass


class ChainIntegrityError(StoreError):
    pass


class StoreLockedError(StoreError):
    pass


class UnknownRecordError(KeyError):
    pass


def local_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_transition_iri() -> str:
    return f"{TRANSITION_IRI_PREFIX}{uuid.uuid4()}"


def acquire_writer_lock(root: Path) -> int:
    root.mkdir(mode=STORE_FOLDER_MODE, parents=True, exist_ok=True)
    descriptor = os.open(root / LOCK_NAME, os.O_RDWR | os.O_CREAT, LOCK_FILE_MODE)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        os.close(descriptor)
        raise StoreLockedError(f"{root} is already open for writing by another store") from error
    return descriptor


@contextlib.contextmanager
def read_only_ledger(root: Path) -> Iterator[tuple[VerifyResult, Ledger]]:
    if not (root / LEDGER_NAME).is_file():
        raise StoreError(f"there is no store at {root}")
    lock = acquire_writer_lock(root)
    try:
        with Ledger._open_read_only(root) as ledger:
            yield ledger._verify(tolerate_trailing_head=True), ledger
    except sqlite3.Error as error:
        raise StoreError(f"the ledger in {root} cannot be read: {error}") from error
    finally:
        os.close(lock)


def canonical_graph_body(record_iri: str, body: bytes) -> bytes:
    statements = {
        statement_of((skolemised(record_iri, subject), predicate, skolemised(record_iri, obj)))
        for subject, predicate, obj in parse_ntriples(body)
    }
    return "".join(f"{statement}\n" for statement in sorted(statements)).encode("utf-8")


def prepared_body(kind: EventKind, record_iri: str, body: bytes | None) -> bytes | None:
    if body is None:
        return None
    try:
        if kind is EventKind.LAYER1_UNIT:
            body.decode("utf-8")
            return body
        return canonical_graph_body(record_iri, body)
    except ValueError as error:
        raise StoreError(f"{kind} body refused: {error}") from error


def record_kinds(entries: Iterable[ChainEntry]) -> dict[str, EventKind]:
    return {entry.record_iri: entry.kind for entry in entries}


def present_bodies(entries: Iterable[ChainEntry], content: ContentRead) -> dict[str, bytes]:
    bodies: dict[str, bytes] = {}
    for entry in entries:
        address = entry.content_sha256
        if address is None or address in bodies:
            continue
        data = content(address)
        if data is not None:
            bodies[address] = data
    return bodies


def blob_holders(entries: Iterable[ChainEntry], blobs: set[str]) -> set[str]:
    return {entry.record_iri for entry in entries if entry.content_sha256 in blobs}


def reproduces_any(windows: frozenset[str], kind: EventKind, body: bytes) -> bool:
    return any(shares_window(windows, text) for text in record_texts(kind, body))


def with_descriptions(entries: Iterable[ChainEntry], records: set[str]) -> set[str]:
    return records | {entry.record_iri for entry in entries if described_unit(entry) in records}


def requested_blobs(entries: Iterable[ChainEntry], requested: set[str], bodies: dict[str, bytes]) -> set[str]:
    return {
        entry.content_sha256
        for entry in entries
        if entry.record_iri in requested and entry.content_sha256 is not None and entry.content_sha256 in bodies
    }


def source_blobs(entries: Iterable[ChainEntry], blobs: set[str]) -> list[str]:
    return sorted(
        {
            entry.content_sha256
            for entry in entries
            if entry.kind is EventKind.LAYER1_UNIT
            and entry.content_sha256 is not None
            and entry.content_sha256 in blobs
        }
    )


def quoting_blobs(
    entries: Iterable[ChainEntry], records: set[str], bodies: dict[str, bytes], windows: frozenset[str]
) -> set[str]:
    return {
        entry.content_sha256
        for entry in entries
        if entry.record_iri not in records
        and entry.content_sha256 is not None
        and entry.content_sha256 in bodies
        and reproduces_any(windows, entry.kind, bodies[entry.content_sha256])
    }


def closed_erasure(
    entries: Sequence[ChainEntry], records: set[str], blobs: set[str], bodies: dict[str, bytes]
) -> tuple[set[str], set[str]]:
    while True:
        grown_records = with_descriptions(entries, records | blob_holders(entries, blobs))
        grown_blobs = blobs | requested_blobs(entries, grown_records, bodies)
        if grown_records == records and grown_blobs == blobs:
            return records, blobs
        records, blobs = grown_records, grown_blobs


def erasure_plan(entries: Sequence[ChainEntry], requested: set[str], content: ContentRead) -> tuple[set[str], set[str]]:
    requested = with_descriptions(entries, requested)
    bodies = present_bodies(entries, content)
    blobs = requested_blobs(entries, requested, bodies)
    records = requested | blob_holders(entries, blobs)
    windows = passage_windows(bodies[address].decode("utf-8") for address in source_blobs(entries, blobs))
    erased_blobs = blobs | quoting_blobs(entries, records, bodies, windows)
    return closed_erasure(entries, requested, erased_blobs, bodies)


def erased_passages(entries: Iterable[ChainEntry], blobs: set[str], content: ContentRead) -> frozenset[str]:
    bodies = (content(address) for address in source_blobs(entries, blobs))
    return passage_windows(body.decode("utf-8") for body in bodies if body is not None)


def all_erased_records(entries: Iterable[ChainEntry]) -> set[str]:
    return {record for entry in entries for record in erased_records(entry)}


def strings_of(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from strings_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings_of(item)


def turtle_texts(body: str) -> list[str]:
    try:
        graph = rdflib.Graph().parse(data=body, format="turtle")
    except (AssertionError, SyntaxError, LookupError, RecursionError, ValueError, rdflib.exceptions.ParserError):
        return []
    terms = {term for triple in graph for term in triple}
    datatypes = {term.datatype for term in terms if isinstance(term, rdflib.Literal) and term.datatype is not None}
    return [str(term) for term in terms | datatypes]


def staged_texts(text: str) -> list[str]:
    try:
        entry = json.loads(text)
    except ValueError:
        return [text]
    is_turtle = isinstance(entry, dict) and entry.get("kind") == TURTLE
    return [text, *strings_of(entry), *(turtle_texts(str(entry.get("body"))) if is_turtle else [])]


def holds_erased(text: str, erased: set[str], windows: frozenset[str]) -> bool:
    if not erased and not windows:
        return False
    parts = staged_texts(text)
    if any(record in part for part in parts for record in erased):
        return True
    return bool(windows) and any(shares_window(windows, part) for part in parts)


def authorization_problem(
    entries: Sequence[ChainEntry],
    authorized_by: str | None,
    attributed_to: str | None,
    user_iri: str,
    affected: set[str],
) -> str | None:
    if authorized_by is None or not is_iri(authorized_by):
        return "a state transition needs the IRI of the confirmation act that authorizes it"
    if attributed_to is None or not is_iri(attributed_to):
        return "a state transition needs the IRI of the user it is attributed to"
    if attributed_to != user_iri:
        return f"a state transition is attributed only to the store's user, not to {attributed_to}"
    kinds = record_kinds(entries)
    if authorized_by not in kinds:
        return f"the confirmation act {authorized_by} is not on the chain"
    if kinds[authorized_by] is not CONFIRMATION_ACT_KIND:
        return f"the confirmation act {authorized_by} is a {kinds[authorized_by]}, not a {CONFIRMATION_ACT_KIND}"
    if derive_states(entries)[authorized_by].state in FINAL_STATES:
        return f"the confirmation act {authorized_by} is erased or retracted"
    if authorized_by in affected:
        return f"the confirmation act {authorized_by} is among the records it would change"
    return None


def require_authorization(
    entries: Sequence[ChainEntry],
    authorized_by: str | None,
    attributed_to: str | None,
    user_iri: str,
    affected: set[str],
    refused: type[TransitionRefusedError],
) -> tuple[str, str]:
    problem = authorization_problem(entries, authorized_by, attributed_to, user_iri, affected)
    if problem is not None:
        raise refused(problem)
    return str(authorized_by), str(attributed_to)


def require_opaque_iris(draft: EntryDraft, user_iri: str) -> EntryDraft:
    problems = chain_iri_problems(validate_draft(draft), user_iri)
    if problems:
        raise StoreError(f"{draft.kind} refused: {'; '.join(problems)}")
    return draft


def require_known(entries: Iterable[ChainEntry], record_iris: set[str]) -> None:
    unknown = record_iris - record_kinds(entries).keys()
    if unknown:
        raise UnknownRecordError(sorted(unknown))


class Store:
    def __init__(
        self,
        root: Path,
        ledger: Ledger,
        index: Index,
        clock: Callable[[], str],
        user_iri: str,
        lock: int,
        trash: TrashMover = system_trash,
    ) -> None:
        self.root = root
        self._trash = trash
        self._ledger = ledger
        self._index = index
        self.clock = clock
        self.user_iri = user_iri
        self.lock = lock
        self._malformed_row_seen = False
        self._in_batch = False
        self._in_tentative = False

    @classmethod
    def open(
        cls,
        root: Path,
        user_iri: str,
        index_factory: IndexFactory = SqliteIndex.open,
        clock: Callable[[], str] = local_now,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        trash: TrashMover = system_trash,
    ) -> Self:
        if not is_iri(user_iri):
            raise StoreError(f"the store's user must be an IRI, got {user_iri!r}")
        lock = acquire_writer_lock(root)
        try:
            ledger = Ledger.open(root, busy_timeout_ms)
        except BaseException:
            os.close(lock)
            raise
        try:
            index = index_factory(root, busy_timeout_ms)
        except BaseException:
            ledger.close()
            os.close(lock)
            raise
        store = cls(root, ledger, index, clock, user_iri, lock, trash)
        try:
            store.settle()
        except BaseException:
            store.close()
            raise
        return store

    def close(self) -> None:
        try:
            self._index.close()
            self._ledger.close()
        finally:
            os.close(self.lock)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    def _append(
        self,
        kind: EventKind,
        record_iri: str,
        body: bytes | None = None,
        refs: Sequence[str] = (),
        *,
        origin_location: str | None = None,
        ontology_sha256: str | None = None,
        at: str | None = None,
    ) -> ChainEntry:
        prepared = prepared_body(kind, record_iri, body)
        draft = EntryDraft(
            kind=kind,
            record_iri=record_iri,
            at=self.clock() if at is None else at,
            content_sha256=None if prepared is None else sha256_hex(prepared),
            refs=tuple(refs),
            ontology_sha256=ontology_sha256,
        )
        return self._write(draft, prepared, origin_location)

    @contextlib.contextmanager
    def batch(self) -> Iterator[None]:
        self.require_no_batch()
        self.settle()
        self.require_intact()
        with self._ledger._transaction():
            self._in_batch = True
            try:
                yield
            finally:
                self._in_batch = False

    def require_no_batch(self) -> None:
        if self._in_batch:
            raise StoreError("a batch is open; only appends and check results join it")

    def _record_draft(
        self, draft: EntryDraft, body: bytes | None, origin_location: str | None, required: Sequence[str]
    ) -> ChainEntry:
        if self._ledger.has_record(draft.record_iri):
            raise DuplicateRecordError(draft.record_iri)
        for record_iri in required:
            if not self._ledger.has_record(record_iri):
                raise UnknownRecordError(record_iri)
        return self._ledger._record(require_opaque_iris(draft, self.user_iri), body, origin_location)

    def _write(
        self, draft: EntryDraft, body: bytes | None, origin_location: str | None, required: Sequence[str] = ()
    ) -> ChainEntry:
        if self._in_batch:
            entry = self._record_draft(draft, body, origin_location, required)
        else:
            self.settle()
            self.require_intact()
            with self._ledger._transaction():
                entry = self._record_draft(draft, body, origin_location, required)
        self._index._apply(entry, body)
        return entry

    def _retract(self, record_iris: Iterable[str], authorized_by: str | None, attributed_to: str | None) -> ChainEntry:
        targets = set(record_iris)
        if not targets:
            raise RetractionRefusedError("a retraction needs at least one record")
        self.require_no_batch()
        self.settle()
        self.require_intact()
        with self._ledger._transaction():
            entries = self.chain_entries()
            require_known(entries, targets)
            act, user = require_authorization(
                entries, authorized_by, attributed_to, self.user_iri, targets, RetractionRefusedError
            )
            draft = EntryDraft(
                kind=EventKind.RETRACTION,
                record_iri=new_transition_iri(),
                at=self.clock(),
                refs=transition_refs(act, user, targets),
            )
            entry = self._ledger._record(require_opaque_iris(draft, self.user_iri), None)
        self._index._apply(entry, None)
        return entry

    def _erase(
        self,
        record_iris: Iterable[str],
        reason: ErasureReason,
        authorized_by: str | None,
        attributed_to: str | None,
    ) -> ErasureReceipt:
        requested = set(record_iris)
        if not requested:
            raise ErasureRefusedError("an erasure needs at least one record")
        self.require_no_batch()
        self.settle()
        self.require_intact()
        with self._ledger._transaction():
            entries = self.chain_entries()
            require_known(entries, requested)
            records, blobs = erasure_plan(entries, requested, self._ledger.content)
            act, user = require_authorization(
                entries, authorized_by, attributed_to, self.user_iri, records, ErasureRefusedError
            )
            draft = EntryDraft(
                kind=EventKind.ERASURE,
                record_iri=new_transition_iri(),
                at=self.clock(),
                refs=transition_refs(act, user, records),
                erased=tuple(sorted(blobs)),
                reason=ErasureReason(reason),
            )
            checked = require_opaque_iris(draft, self.user_iri)
            self._trash_staged_holders(
                records | all_erased_records(entries), erased_passages(entries, blobs, self._ledger.content)
            )
            receipt = self._ledger._record_erasure(checked)
        self._index._apply(receipt.entry, None)
        return dataclasses.replace(receipt, scrubbed=self.settle())

    def integrity_problem(self) -> str | None:
        if self._malformed_row_seen:
            return "a chain row cannot be decoded"
        self._ledger._reconcile_anchor()
        head = self._ledger.verify_head()
        if not head.ok:
            return f"the chain tip does not match the head anchor from seq {head.first_bad_seq}"
        return None

    def require_intact(self) -> None:
        problem = self.integrity_problem()
        if problem is not None:
            raise ChainIntegrityError(f"{problem}; writes, retractions and erasures are refused until it is repaired")

    def chain_entries(self) -> list[ChainEntry]:
        try:
            return self._ledger.entries()
        except MalformedRowError as error:
            self._malformed_row_seen = True
            raise ChainIntegrityError(str(error)) from error

    def _apply_missing_entries(self) -> None:
        applied = self._index.applied_seq()
        last = self._ledger.last_seq()
        if applied == last:
            return
        if applied > last:
            self.rebuild_index()
            return
        for entry in self._ledger.entries_after(applied):
            body = None if entry.content_sha256 is None else self._ledger.content(entry.content_sha256)
            self._index._apply(entry, body)

    def catch_up(self) -> None:
        if self._in_batch or self.integrity_problem() is not None:
            return
        try:
            self._apply_missing_entries()
        except MalformedRowError:
            self._malformed_row_seen = True

    def settle(self) -> bool:
        if self._in_batch:
            return True
        self.catch_up()
        if not self._ledger.scrub_owed():
            return True
        files_clean = self._scrub_derived_files()
        ledger_clean = self._ledger.checkpoint()
        index_clean = self._index.checkpoint()
        index_complete = self._index.applied_seq() == self._ledger.last_seq()
        if not (files_clean and ledger_clean and index_clean and index_complete):
            return False
        self._ledger._clear_scrub_owed()
        return True

    def _scrub_derived_files(self) -> bool:
        (self.root / READ_CACHE_KEY).unlink(missing_ok=True)
        for path in self.root.glob(f"{READ_CACHE_PREFIX}*"):
            path.unlink(missing_ok=True)
        for path in journal_dir(self.root).glob(TEMPORARY_PATTERN):
            path.unlink(missing_ok=True)
        try:
            self._trash_staged_holders(all_erased_records(self._ledger.entries()), frozenset())
        except TrashError:
            return False
        return True

    def _staged_files(self) -> list[Path]:
        folders = (journal_dir(self.root), discarded_dir(self.root))
        return [path for folder in folders for path in sorted(folder.glob(f"*{SUFFIX}"))]

    def _trash_staged_holders(self, erased: set[str], windows: frozenset[str]) -> None:
        failures = []
        for path in self._staged_files():
            try:
                if holds_erased(path.read_bytes().decode("utf-8", errors="replace"), erased, windows):
                    self._trash(path)
            except OSError as error:
                failures.append(str(error))
        if failures:
            raise TrashError("; ".join(failures))

    def entries(self) -> list[ChainEntry]:
        return self._ledger.entries()

    def tip(self) -> ChainTip:
        return self._ledger.tip()

    def hash_at(self, seq: int) -> str | None:
        return self._ledger.hash_at(seq)

    def content(self, sha256: str) -> bytes | None:
        return self._ledger.content(sha256)

    def origins(self, sha256: str) -> tuple[OriginLocation, ...]:
        return self._ledger.origins(sha256)

    def verify(self) -> VerifyResult:
        return self._ledger._verify()

    def states(self) -> dict[str, DerivedState]:
        self.catch_up()
        return derive_states(self._ledger.entries(), self._ledger.content)

    def state(self, record_iri: str) -> DerivedState:
        states = self.states()
        if record_iri not in states:
            raise UnknownRecordError(record_iri)
        return states[record_iri]

    def lexical(
        self,
        query: str,
        k: int,
        states: frozenset[RecordState] = SEARCHABLE_STATES,
        session_prefix: str | None = None,
    ) -> list[str]:
        self.catch_up()
        return self._index.lexical(query, k, states, session_prefix)

    def neighbourhood(self, iri: str, hops: int = 1) -> list[str]:
        self.catch_up()
        return self._index.neighbourhood(iri, hops)

    def match(self, s: str | None, p: str | None, o: str | None, states: frozenset[RecordState]) -> list[Triple]:
        self.catch_up()
        return self._index.match(s, p, o, states)

    def match_applied(
        self, s: str | None, p: str | None, o: str | None, states: frozenset[RecordState]
    ) -> list[Triple]:
        return self._index.match(s, p, o, states)

    def accepted_triples(self) -> list[Triple]:
        self.catch_up()
        return self._index.accepted_triples()

    @contextlib.contextmanager
    def _tentative_closure(self, record_iris: Sequence[str]) -> Iterator[tuple[ClosureLookup, ClosureChange]]:
        self.catch_up()
        with self._index._tentative_closure(record_iris) as tentative:
            self._in_tentative = True
            try:
                yield tentative
            finally:
                self._in_tentative = False

    def view_is_committed(self) -> bool:
        return not (self._in_batch or self._in_tentative)

    def record_entry(self, record_iri: str) -> ChainEntry | None:
        return self._ledger.record_entry(record_iri)

    def rebuild_index(self) -> None:
        self._index._rebuild(self._ledger.entries(), self._ledger)

    def files(self) -> list[Path]:
        read_cache = sorted(self.root.glob(f"{READ_CACHE_PREFIX}*"))
        return [*self._ledger.files(), self.root / LOCK_NAME, *self._index.files(), *read_cache]
