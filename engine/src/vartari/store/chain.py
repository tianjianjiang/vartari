import dataclasses
import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from vartari.hashing import canonical_json, sha256_hex

CHAIN_FORMAT_VERSION = 1
GENESIS_HASH = "0" * 64
SHA256_HEX_PATTERN = re.compile(r"[0-9a-f]{64}")
IRI_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`]+")
OPAQUE_IRI_PATTERN = re.compile(r"urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TRANSITION_AUTHORIZED_BY_POSITION = 0
TRANSITION_ATTRIBUTED_TO_POSITION = 1
TRANSITION_TARGETS_START = 2
REASON_SEQ_OUT_OF_ORDER = "seq_out_of_order"
REASON_PREVIOUS_HASH_MISMATCH = "previous_hash_mismatch"
REASON_ENTRY_HASH_MISMATCH = "entry_hash_mismatch"


class EventKind(StrEnum):
    LAYER1_UNIT = "layer1_unit"
    ANNOTATION = "annotation"
    ONTOLOGY_ASSERTION = "ontology_assertion"
    CHECK_RESULT = "check_result"
    CONTEST_MARK = "contest_mark"
    SUSPECTED_FILL_IN = "suspected_fill_in"
    RETRY = "retry"
    RETRACTION = "retraction"
    ERASURE = "erasure"
    UNIT_DESCRIPTION = "unit_description"


class Verdict(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    TIMEOUT = "timeout"
    DEFERRED = "deferred"


class ErasureReason(StrEnum):
    CONFIDENTIALITY = "confidentiality"
    PRIVACY = "privacy"
    LEGAL = "legal"


ONTOLOGY_HASH_KINDS = frozenset({EventKind.CHECK_RESULT, EventKind.CONTEST_MARK})
TRANSITION_KINDS = frozenset({EventKind.RETRACTION, EventKind.ERASURE})


class ChainEntryError(ValueError):
    pass


@dataclass(frozen=True)
class EntryDraft:
    kind: EventKind
    record_iri: str
    at: str
    content_sha256: str | None = None
    refs: tuple[str, ...] = ()
    ontology_sha256: str | None = None
    verdict: Verdict | None = None
    erased: tuple[str, ...] = ()
    reason: ErasureReason | None = None


@dataclass(frozen=True)
class ChainEntry:
    seq: int
    kind: EventKind
    record_iri: str
    at: str
    content_sha256: str | None
    refs: tuple[str, ...]
    ontology_sha256: str | None
    verdict: Verdict | None
    erased: tuple[str, ...]
    reason: ErasureReason | None
    previous_hash: str
    hash: str


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    first_bad_seq: int | None = None
    reason: str | None = None


VERIFIED = VerifyResult(ok=True)


def is_sha256_hex(value: str | None) -> bool:
    return value is not None and SHA256_HEX_PATTERN.fullmatch(value) is not None


def is_iri(value: str | None) -> bool:
    return value is not None and IRI_PATTERN.fullmatch(value) is not None


def has_local_offset(timestamp: str) -> bool:
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return False
    return parsed.utcoffset() is not None


def enum_problems(draft: EntryDraft) -> list[str]:
    problems = []
    if not isinstance(draft.kind, EventKind):
        problems.append("kind is not an event kind")
    if draft.verdict is not None and not isinstance(draft.verdict, Verdict):
        problems.append("verdict is not a verdict")
    if draft.reason is not None and not isinstance(draft.reason, ErasureReason):
        problems.append("reason is not a reason category")
    return problems


def field_format_problems(draft: EntryDraft) -> list[str]:
    problems = []
    if not is_iri(draft.record_iri):
        problems.append("record_iri is not an IRI")
    if not has_local_offset(draft.at):
        problems.append("at is not an ISO 8601 timestamp with an offset")
    if draft.content_sha256 is not None and not is_sha256_hex(draft.content_sha256):
        problems.append("content_sha256 is not a SHA-256 hex digest")
    if not all(is_iri(ref) for ref in draft.refs):
        problems.append("refs hold a value that is not an IRI")
    if draft.ontology_sha256 is not None and not is_sha256_hex(draft.ontology_sha256):
        problems.append("ontology_sha256 is not a SHA-256 hex digest")
    return problems


def ontology_hash_problems(draft: EntryDraft) -> list[str]:
    carries_hash = draft.kind in ONTOLOGY_HASH_KINDS
    if carries_hash and draft.ontology_sha256 is None:
        return [f"{draft.kind} needs an ontology hash"]
    if not carries_hash and draft.ontology_sha256 is not None:
        return ["an ontology hash is carried only by a check result or a contest mark"]
    return []


def check_result_problems(draft: EntryDraft) -> list[str]:
    problems = []
    is_check_result = draft.kind is EventKind.CHECK_RESULT
    if is_check_result != (draft.verdict is not None):
        problems.append("a verdict is carried by a check result and only by one")
    if is_check_result and not draft.refs:
        problems.append("a check result needs its target record in refs")
    return problems


def erasure_problems(draft: EntryDraft) -> list[str]:
    problems = []
    is_erasure = draft.kind is EventKind.ERASURE
    if not all(is_sha256_hex(erased) for erased in draft.erased):
        problems.append("erased holds a value that is not a SHA-256 hex digest")
    if not is_erasure and (draft.erased or draft.reason is not None):
        problems.append("erased and reason are carried only by an erasure")
    if is_erasure and draft.reason is None:
        problems.append("an erasure needs a reason category")
    return problems


def ref_count_problems(draft: EntryDraft) -> list[str]:
    problems = []
    if draft.kind is EventKind.UNIT_DESCRIPTION and len(draft.refs) != 1:
        problems.append("a unit description needs exactly one ref, its layer-1 unit")
    if draft.kind in TRANSITION_KINDS and len(draft.refs) <= TRANSITION_TARGETS_START:
        problems.append(f"{draft.kind} needs its confirmation act, its user and at least one record in refs")
    return problems


DRAFT_CHECKS = (
    enum_problems,
    field_format_problems,
    ontology_hash_problems,
    check_result_problems,
    erasure_problems,
    ref_count_problems,
)


def draft_problems(draft: EntryDraft) -> list[str]:
    return [problem for check in DRAFT_CHECKS for problem in check(draft)]


def is_opaque_iri(value: str) -> bool:
    return OPAQUE_IRI_PATTERN.fullmatch(value) is not None


def chain_iri_problems(draft: EntryDraft | ChainEntry, user_iri: str) -> list[str]:
    problems = []
    if not is_opaque_iri(draft.record_iri):
        problems.append("record_iri is not an opaque urn:uuid IRI")
    for position, ref in enumerate(draft.refs):
        attribution = draft.kind in TRANSITION_KINDS and position == TRANSITION_ATTRIBUTED_TO_POSITION
        if attribution and ref == user_iri:
            continue
        if not is_opaque_iri(ref):
            problems.append(f"refs[{position}] is not an opaque urn:uuid IRI")
    return problems


def validate_draft(draft: EntryDraft) -> EntryDraft:
    problems = draft_problems(draft)
    if problems:
        raise ChainEntryError("; ".join(problems))
    return draft


def entry_body(entry: ChainEntry | EntryDraft, seq: int, previous_hash: str) -> dict[str, object]:
    return {
        "v": CHAIN_FORMAT_VERSION,
        "seq": seq,
        "kind": str(entry.kind),
        "record_iri": entry.record_iri,
        "at": entry.at,
        "content_sha256": entry.content_sha256,
        "refs": list(entry.refs),
        "ontology_sha256": entry.ontology_sha256,
        "verdict": None if entry.verdict is None else str(entry.verdict),
        "erased": list(entry.erased),
        "reason": None if entry.reason is None else str(entry.reason),
        "previous_hash": previous_hash,
    }


def canonical_entry_body(entry: ChainEntry) -> bytes:
    return canonical_json(entry_body(entry, entry.seq, entry.previous_hash))


def link_digest(previous_hash: str, payload_sha256: str) -> str:
    return sha256_hex(bytes.fromhex(previous_hash) + bytes.fromhex(payload_sha256))


def link_hash(previous_hash: str, body: bytes) -> str:
    return link_digest(previous_hash, hashlib.sha256(body).hexdigest())


def recomputed_hash(entry: ChainEntry) -> str:
    return link_hash(entry.previous_hash, canonical_entry_body(entry))


def seal(draft: EntryDraft, seq: int, previous_hash: str) -> ChainEntry:
    validate_draft(draft)
    body = canonical_json(entry_body(draft, seq, previous_hash))
    fields = {field.name: getattr(draft, field.name) for field in dataclasses.fields(EntryDraft)}
    return ChainEntry(seq=seq, previous_hash=previous_hash, hash=link_hash(previous_hash, body), **fields)


def verify(entries: Iterable[ChainEntry]) -> VerifyResult:
    previous_hash = GENESIS_HASH
    for position, entry in enumerate(entries):
        if entry.seq != position:
            return VerifyResult(ok=False, first_bad_seq=position, reason=REASON_SEQ_OUT_OF_ORDER)
        if entry.previous_hash != previous_hash:
            return VerifyResult(ok=False, first_bad_seq=position, reason=REASON_PREVIOUS_HASH_MISMATCH)
        if recomputed_hash(entry) != entry.hash:
            return VerifyResult(ok=False, first_bad_seq=position, reason=REASON_ENTRY_HASH_MISMATCH)
        previous_hash = entry.hash
    return VERIFIED


def transition_refs(authorized_by: str, attributed_to: str, targets: Iterable[str]) -> tuple[str, ...]:
    return (authorized_by, attributed_to, *sorted(set(targets)))


def check_result_draft(
    record_iri: str,
    target_iri: str,
    verdict: Verdict,
    ontology_sha256: str | None,
    at: str,
    content_sha256: str | None = None,
    contest_with: Iterable[str] = (),
) -> EntryDraft:
    return EntryDraft(
        kind=EventKind.CHECK_RESULT,
        record_iri=record_iri,
        at=at,
        content_sha256=content_sha256,
        refs=(target_iri, *contest_with),
        ontology_sha256=ontology_sha256,
        verdict=verdict,
    )


def transition_targets(entry: ChainEntry) -> tuple[str, ...]:
    return entry.refs[TRANSITION_TARGETS_START:] if entry.kind in TRANSITION_KINDS else ()


def erased_records(entry: ChainEntry) -> tuple[str, ...]:
    return transition_targets(entry) if entry.kind is EventKind.ERASURE else ()


def retracted_records(entry: ChainEntry) -> tuple[str, ...]:
    return transition_targets(entry) if entry.kind is EventKind.RETRACTION else ()


def transition_authorized_by(entry: ChainEntry) -> str:
    return entry.refs[TRANSITION_AUTHORIZED_BY_POSITION]


def transition_attributed_to(entry: ChainEntry) -> str:
    return entry.refs[TRANSITION_ATTRIBUTED_TO_POSITION]


def check_target(entry: ChainEntry) -> str:
    return entry.refs[0]


def described_unit(entry: ChainEntry) -> str | None:
    return entry.refs[0] if entry.kind is EventKind.UNIT_DESCRIPTION else None
