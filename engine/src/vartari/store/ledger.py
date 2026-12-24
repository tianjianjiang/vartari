import contextlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self

from vartari.hashing import canonical_json, sha256_hex
from vartari.store.chain import (
    GENESIS_HASH,
    VERIFIED,
    ChainEntry,
    EntryDraft,
    ErasureReason,
    EventKind,
    Verdict,
    VerifyResult,
    erased_records,
    seal,
    verify,
)

LEDGER_NAME = "ledger.db"
HEAD_ANCHOR_NAME = "ledger.head"
HEAD_ANCHOR_TEMPORARY_SUFFIX = ".tmp"
HEAD_INTENT_NAME = "ledger.head.intent"
SQLITE_SIDE_FILE_SUFFIXES = ("-wal", "-shm")
EMPTY_CHAIN_SEQ = -1
REASON_CONTENT_MISSING = "content_missing"
REASON_CONTENT_HASH_MISMATCH = "hash_mismatch"
REASON_HEAD_MISMATCH = "head_mismatch"
REASON_MALFORMED_ROW = "malformed_row"
MALFORMED_ROW_ERRORS = (ValueError, TypeError)
CHAIN_COLUMNS = (
    "seq",
    "kind",
    "record_iri",
    "at",
    "content_sha256",
    "refs",
    "ontology_sha256",
    "verdict",
    "erased",
    "reason",
    "previous_hash",
    "hash",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS chain (
    seq INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    record_iri TEXT NOT NULL,
    at TEXT NOT NULL,
    content_sha256 TEXT,
    refs TEXT NOT NULL,
    ontology_sha256 TEXT,
    verdict TEXT,
    erased TEXT NOT NULL,
    reason TEXT,
    previous_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chain_record_iri ON chain (record_iri);
CREATE TABLE IF NOT EXISTS content (
    sha256 TEXT PRIMARY KEY,
    bytes BLOB NOT NULL,
    origins TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scrub_owed (
    erasure_seq INTEGER PRIMARY KEY
);
"""
SELECT_CHAIN = f"SELECT {', '.join(CHAIN_COLUMNS)} FROM chain ORDER BY seq"
SELECT_CHAIN_AFTER = f"SELECT {', '.join(CHAIN_COLUMNS)} FROM chain WHERE seq > ? ORDER BY seq"
INSERT_CHAIN = f"INSERT INTO chain ({', '.join(CHAIN_COLUMNS)}) VALUES ({', '.join('?' for _ in CHAIN_COLUMNS)})"

ChainRow = tuple[int, str, str, str, str | None, str, str | None, str | None, str, str | None, str, str]
ChainTip = tuple[int, str]


def sqlite_library_version() -> str:
    return sqlite3.sqlite_version


class LedgerError(RuntimeError):
    pass


class HeadMismatchError(LedgerError):
    pass


class MalformedRowError(LedgerError):
    pass


@dataclass(frozen=True)
class OriginLocation:
    content_sha256: str
    location: str
    ingested_at: str


@dataclass(frozen=True)
class ErasureReceipt:
    entry: ChainEntry
    erased_records: tuple[str, ...]
    origin_locations: tuple[OriginLocation, ...]
    scrubbed: bool = False


def encode_iris(values: tuple[str, ...]) -> str:
    return canonical_json(list(values)).decode("utf-8")


def decode_iris(encoded: str) -> tuple[str, ...]:
    values = json.loads(encoded)
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError(f"not a JSON list of strings: {encoded!r}")
    return tuple(values)


def entry_to_row(entry: ChainEntry) -> ChainRow:
    return (
        entry.seq,
        str(entry.kind),
        entry.record_iri,
        entry.at,
        entry.content_sha256,
        encode_iris(entry.refs),
        entry.ontology_sha256,
        None if entry.verdict is None else str(entry.verdict),
        encode_iris(entry.erased),
        None if entry.reason is None else str(entry.reason),
        entry.previous_hash,
        entry.hash,
    )


def row_to_entry(row: ChainRow) -> ChainEntry:
    seq, kind, record_iri, at, content_sha256, refs, ontology_sha256, verdict, erased, reason, previous, hash_ = row
    return ChainEntry(
        seq=seq,
        kind=EventKind(kind),
        record_iri=record_iri,
        at=at,
        content_sha256=content_sha256,
        refs=decode_iris(refs),
        ontology_sha256=ontology_sha256,
        verdict=None if verdict is None else Verdict(verdict),
        erased=decode_iris(erased),
        reason=None if reason is None else ErasureReason(reason),
        previous_hash=previous,
        hash=hash_,
    )


def decode_row(row: ChainRow) -> ChainEntry:
    try:
        return row_to_entry(row)
    except MALFORMED_ROW_ERRORS as error:
        raise MalformedRowError(f"chain row {row[0]!r} cannot be decoded: {error}") from error


def encode_origins(origins: Sequence[tuple[str, str]]) -> str:
    return canonical_json(sorted({tuple(origin) for origin in origins})).decode("utf-8")


def decode_origins(sha256: str, encoded: str) -> tuple[OriginLocation, ...]:
    return tuple(OriginLocation(sha256, location, ingested_at) for location, ingested_at in json.loads(encoded))


def last_erasure_seq_by_content(entries: Sequence[ChainEntry]) -> dict[str, int]:
    return {erased: entry.seq for entry in entries if entry.kind is EventKind.ERASURE for erased in entry.erased}


def verify_content(entries: Sequence[ChainEntry], read_content: Callable[[str], bytes | None]) -> VerifyResult:
    erased_at = last_erasure_seq_by_content(entries)
    for entry in entries:
        address = entry.content_sha256
        if address is None or erased_at.get(address, -1) > entry.seq:
            continue
        data = read_content(address)
        if data is None:
            return VerifyResult(ok=False, first_bad_seq=entry.seq, reason=REASON_CONTENT_MISSING)
        if sha256_hex(data) != address:
            return VerifyResult(ok=False, first_bad_seq=entry.seq, reason=REASON_CONTENT_HASH_MISMATCH)
    return VERIFIED


def encode_anchor(tip: ChainTip) -> bytes:
    seq, hash_ = tip
    return canonical_json({"seq": seq, "hash": hash_})


def decode_anchor(data: bytes) -> ChainTip | None:
    try:
        decoded = json.loads(data)
    except ValueError:
        return None
    if not isinstance(decoded, dict):
        return None
    seq, hash_ = decoded.get("seq"), decoded.get("hash")
    if not isinstance(seq, int) or not isinstance(hash_, str):
        return None
    return seq, hash_


def first_unanchored_seq(anchor: ChainTip | None, tip: ChainTip) -> int:
    if anchor is None or anchor[0] == tip[0]:
        return tip[0]
    return min(anchor[0], tip[0]) + 1


class Ledger:
    def __init__(self, path: Path, connection: sqlite3.Connection) -> None:
        self.path = path
        self.connection = connection
        self.anchor_path = path.with_name(HEAD_ANCHOR_NAME)
        self.intent_path = path.with_name(HEAD_INTENT_NAME)

    @classmethod
    def open(cls, root: Path, busy_timeout_ms: int) -> Self:
        root.mkdir(parents=True, exist_ok=True)
        path = root / LEDGER_NAME
        connection = sqlite3.connect(path, isolation_level=None)
        connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        journal_mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if journal_mode != "wal":
            connection.close()
            raise LedgerError(f"{path} refused WAL mode and reports {journal_mode}")
        connection.execute("PRAGMA secure_delete=ON")
        connection.executescript(SCHEMA)
        ledger = cls(path, connection)
        ledger._reconcile_anchor()
        if ledger.read_anchor() == ledger.tip():
            ledger._clear_intent()
        return ledger

    @classmethod
    def _open_read_only(cls, root: Path) -> Self:
        path = root / LEDGER_NAME
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
        return cls(path, connection)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    @contextlib.contextmanager
    def _unanchored_transaction(self) -> Iterator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._unanchored_transaction() as connection:
            self._require_anchored_tip()
            start_seq = self.last_seq()
            yield connection
            if self.last_seq() > start_seq + 1:
                self._write_tip(self.intent_path)
        self._write_anchor()
        self._clear_intent()

    def files(self) -> list[Path]:
        candidates = [
            self.path,
            *(self.path.with_name(self.path.name + suffix) for suffix in SQLITE_SIDE_FILE_SUFFIXES),
            self.anchor_path,
            self.intent_path,
        ]
        return [path for path in candidates if path.exists()]

    def entries(self) -> list[ChainEntry]:
        return [decode_row(row) for row in self.connection.execute(SELECT_CHAIN)]

    def entries_after(self, seq: int) -> list[ChainEntry]:
        return [decode_row(row) for row in self.connection.execute(SELECT_CHAIN_AFTER, (seq,))]

    def verify_rows(self) -> VerifyResult:
        for position, row in enumerate(self.connection.execute(SELECT_CHAIN)):
            try:
                row_to_entry(row)
            except MALFORMED_ROW_ERRORS:
                seq = row[0] if isinstance(row[0], int) else position
                return VerifyResult(ok=False, first_bad_seq=seq, reason=REASON_MALFORMED_ROW)
        return VERIFIED

    def record_entry(self, record_iri: str) -> ChainEntry | None:
        row = self.connection.execute(
            f"SELECT {', '.join(CHAIN_COLUMNS)} FROM chain WHERE record_iri = ? ORDER BY seq LIMIT 1", (record_iri,)
        ).fetchone()
        return None if row is None else decode_row(row)

    def has_record(self, record_iri: str) -> bool:
        return self.connection.execute("SELECT 1 FROM chain WHERE record_iri = ?", (record_iri,)).fetchone() is not None

    def content(self, sha256: str) -> bytes | None:
        row = self.connection.execute("SELECT bytes FROM content WHERE sha256 = ?", (sha256,)).fetchone()
        return None if row is None else bytes(row[0])

    def origins(self, sha256: str) -> tuple[OriginLocation, ...]:
        row = self.connection.execute("SELECT origins FROM content WHERE sha256 = ?", (sha256,)).fetchone()
        return () if row is None else decode_origins(sha256, row[0])

    def verify_content(self) -> VerifyResult:
        return verify_content(self.entries(), self.content)

    def _verify(self, *, tolerate_trailing_head: bool = False) -> VerifyResult:
        rows_result = self.verify_rows()
        if not rows_result.ok:
            return rows_result
        entries = self.entries()
        chain_result = verify(entries)
        if not chain_result.ok:
            return chain_result
        head_result = self.verify_head()
        if not (head_result.ok or (tolerate_trailing_head and self._head_is_reconcilable())):
            return head_result
        return verify_content(entries, self.content)

    def head(self, connection: sqlite3.Connection) -> tuple[int, str]:
        row = connection.execute("SELECT seq, hash FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
        return (0, GENESIS_HASH) if row is None else (row[0] + 1, row[1])

    def tip(self) -> ChainTip:
        next_seq, last_hash = self.head(self.connection)
        return next_seq - 1, last_hash

    def last_seq(self) -> int:
        return self.tip()[0]

    def hash_at(self, seq: int) -> str | None:
        if seq == EMPTY_CHAIN_SEQ:
            return GENESIS_HASH
        row = self.connection.execute("SELECT hash FROM chain WHERE seq = ?", (seq,)).fetchone()
        return None if row is None else row[0]

    def read_anchor(self) -> ChainTip | None:
        try:
            data = self.anchor_path.read_bytes()
        except FileNotFoundError:
            return None
        return decode_anchor(data)

    def _write_tip(self, path: Path) -> None:
        temporary = path.with_name(path.name + HEAD_ANCHOR_TEMPORARY_SUFFIX)
        with temporary.open("wb") as handle:
            handle.write(encode_anchor(self.tip()))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    def _write_anchor(self) -> None:
        self._write_tip(self.anchor_path)

    def read_intent(self) -> ChainTip | None:
        try:
            data = self.intent_path.read_bytes()
        except FileNotFoundError:
            return None
        return decode_anchor(data)

    def _clear_intent(self) -> None:
        self.intent_path.unlink(missing_ok=True)

    def previous_hash_at(self, seq: int) -> str | None:
        row = self.connection.execute("SELECT previous_hash FROM chain WHERE seq = ?", (seq,)).fetchone()
        return None if row is None else row[0]

    def anchor_trails_by_one_commit(self, anchor: ChainTip, tip: ChainTip) -> bool:
        anchor_seq, anchor_hash = anchor
        tip_seq, _ = tip
        return (
            tip_seq == anchor_seq + 1
            and self.hash_at(anchor_seq) == anchor_hash
            and self.previous_hash_at(tip_seq) == anchor_hash
        )

    def links_from(self, anchor: ChainTip, tip: ChainTip) -> bool:
        anchor_seq, anchor_hash = anchor
        if self.hash_at(anchor_seq) != anchor_hash:
            return False
        return all(self.previous_hash_at(seq) == self.hash_at(seq - 1) for seq in range(anchor_seq + 1, tip[0] + 1))

    def anchor_trails_by_one_batch(self, anchor: ChainTip, tip: ChainTip) -> bool:
        return self.read_intent() == tip and anchor[0] < tip[0] and self.links_from(anchor, tip)

    def _anchor_trails_by_one_write(self, anchor: ChainTip, tip: ChainTip) -> bool:
        return self.anchor_trails_by_one_commit(anchor, tip) or self.anchor_trails_by_one_batch(anchor, tip)

    def _head_is_reconcilable(self) -> bool:
        anchor = self.read_anchor()
        return anchor is not None and self._anchor_trails_by_one_write(anchor, self.tip())

    def _reconcile_anchor(self) -> None:
        anchor = self.read_anchor()
        tip = self.tip()
        if anchor is None:
            if tip[0] == EMPTY_CHAIN_SEQ:
                self._write_anchor()
            return
        if anchor == tip:
            return
        if self._anchor_trails_by_one_write(anchor, tip):
            self._write_anchor()
            self._clear_intent()

    def _require_anchored_tip(self) -> None:
        self._reconcile_anchor()
        result = self.verify_head()
        if not result.ok:
            raise HeadMismatchError(
                f"the chain tip does not match {self.anchor_path.name} from seq {result.first_bad_seq}; writes refused"
            )

    def verify_head(self) -> VerifyResult:
        anchor = self.read_anchor()
        tip = self.tip()
        if anchor == tip or (anchor is None and tip[0] == EMPTY_CHAIN_SEQ):
            return VERIFIED
        return VerifyResult(ok=False, first_bad_seq=first_unanchored_seq(anchor, tip), reason=REASON_HEAD_MISMATCH)

    def _insert_entry(self, connection: sqlite3.Connection, draft: EntryDraft) -> ChainEntry:
        seq, previous_hash = self.head(connection)
        entry = seal(draft, seq, previous_hash)
        connection.execute(INSERT_CHAIN, entry_to_row(entry))
        return entry

    def _put_content(self, connection: sqlite3.Connection, data: bytes, origin: tuple[str, str] | None) -> str:
        address = sha256_hex(data)
        row = connection.execute("SELECT origins FROM content WHERE sha256 = ?", (address,)).fetchone()
        new_origins = [] if origin is None else [origin]
        if row is None:
            connection.execute(
                "INSERT INTO content (sha256, bytes, origins) VALUES (?, ?, ?)",
                (address, data, encode_origins(new_origins)),
            )
        elif origin is not None:
            known = [(location, at) for location, at in json.loads(row[0])]
            connection.execute(
                "UPDATE content SET origins = ? WHERE sha256 = ?", (encode_origins([*known, origin]), address)
            )
        return address

    def _record(self, draft: EntryDraft, body: bytes | None, origin_location: str | None = None) -> ChainEntry:
        expected_address = None if body is None else sha256_hex(body)
        if draft.content_sha256 != expected_address:
            raise LedgerError("the draft's content_sha256 does not address the body")
        if origin_location is not None and body is None:
            raise LedgerError("an origin location needs a body to belong to")
        origin = None if origin_location is None else (origin_location, draft.at)
        if body is not None:
            self._put_content(self.connection, body, origin)
        return self._insert_entry(self.connection, draft)

    def _record_erasure(self, draft: EntryDraft) -> ErasureReceipt:
        if draft.kind is not EventKind.ERASURE:
            raise LedgerError(f"erase needs an erasure draft, got {draft.kind}")
        origins = tuple(origin for address in draft.erased for origin in self.origins(address))
        entry = self._insert_entry(self.connection, draft)
        self.connection.executemany("DELETE FROM content WHERE sha256 = ?", [(address,) for address in draft.erased])
        self.connection.execute("INSERT INTO scrub_owed (erasure_seq) VALUES (?)", (entry.seq,))
        return ErasureReceipt(entry=entry, erased_records=erased_records(entry), origin_locations=origins)

    def scrub_owed(self) -> bool:
        return self.connection.execute("SELECT 1 FROM scrub_owed LIMIT 1").fetchone() is not None

    def _clear_scrub_owed(self) -> None:
        with self._unanchored_transaction() as connection:
            connection.execute("DELETE FROM scrub_owed")

    def checkpoint(self) -> bool:
        busy, _, _ = self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return not busy
