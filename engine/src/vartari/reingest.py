import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from rdflib import RDF, Literal
from rdflib.namespace import XSD

from vartari.api import HeldUnit, held_units, open_store
from vartari.checkpoint import DEFAULT_COMPILE_LIMIT_S, Validation, outcome_reasons, validated, verified
from vartari.kernel.gate import Candidate, Kernel, KernelError, new_record_iri
from vartari.kernel.tbox import OM
from vartari.store.chain import ChainEntry, EventKind, Verdict
from vartari.store.ntriples import (
    BLANK_PREFIX,
    SKOLEM_PATH,
    Triple,
    iri_value,
    parse_ntriples,
    statement_of,
)
from vartari.store.snapshot import copy_store_files
from vartari.store.states import RecordState
from vartari.store.store import Store, local_now

INGESTION_TIME = f"<{OM.ingestionTime}>"
TYPE_PREDICATE = f"<{RDF.type}>"
INGESTION_CLASS = f"<{OM.Ingestion}>"


class ReingestError(KernelError):
    pass


@dataclass(frozen=True)
class Reingested:
    held: str
    unit: str | None
    verdict: str
    state: str
    reasons: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "held": self.held,
            "unit": self.unit,
            "verdict": self.verdict,
            "state": self.state,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class Skipped:
    held: str
    accepted_in: str

    def to_json(self) -> dict[str, object]:
        return {"held": self.held, "accepted_in": self.accepted_in}


@dataclass(frozen=True)
class ReingestResult:
    held_before: int
    outcomes: tuple[Reingested, ...]
    skipped: tuple[Skipped, ...]
    verify_before: dict[str, object]
    verify: dict[str, object]
    validation: Validation | None

    @property
    def accepted(self) -> tuple[Reingested, ...]:
        return tuple(outcome for outcome in self.outcomes if outcome.verdict == str(Verdict.ACCEPTED))

    @property
    def still_held(self) -> tuple[Reingested, ...]:
        return tuple(outcome for outcome in self.outcomes if outcome.verdict != str(Verdict.ACCEPTED))

    @property
    def braked(self) -> bool:
        return (
            not self.verify_before["ok"]
            or not self.verify["ok"]
            or (self.validation is not None and not self.validation.conforms)
        )

    def to_json(self) -> dict[str, object]:
        return {
            "counts": {
                "held_before": self.held_before,
                "accepted": len(self.accepted),
                "skipped": len(self.skipped),
                "still_held": len(self.still_held),
            },
            "accepted": [outcome.to_json() for outcome in self.accepted],
            "skipped": [skipped.to_json() for skipped in self.skipped],
            "still_held": [outcome.to_json() for outcome in self.still_held],
            "verify": self.verify,
            "validate": None if self.validation is None else self.validation.to_json(),
            "brake": self.braked,
        }


def retargeted(triples: list[Triple], description_iri: str, held: str, unit: str, now: str) -> bytes:
    held_term = f"<{held}>"
    skolem_prefix = f"<{description_iri}{SKOLEM_PATH}"
    ingestions = {
        subject: f"<{new_record_iri()}>"
        for subject, predicate, obj in triples
        if predicate == TYPE_PREDICATE and obj == INGESTION_CLASS
    }
    time = Literal(now, datatype=XSD.dateTime).n3()

    def renamed(term: str) -> str:
        if term == held_term:
            return f"<{unit}>"
        if term.startswith(skolem_prefix):
            return f"{BLANK_PREFIX}{iri_value(term)[len(description_iri) + len(SKOLEM_PATH) :]}"
        return ingestions.get(term, term)

    statements = [
        statement_of((renamed(subject), predicate, time if predicate == INGESTION_TIME else renamed(obj)))
        for subject, predicate, obj in triples
    ]
    return "".join(f"{statement}\n" for statement in sorted(set(statements))).encode("utf-8")


def descriptions_by_unit(entries: list[ChainEntry]) -> dict[str, ChainEntry]:
    found: dict[str, ChainEntry] = {}
    for entry in entries:
        if entry.kind is EventKind.UNIT_DESCRIPTION and len(entry.refs) == 1:
            found.setdefault(entry.refs[0], entry)
    return found


def candidate_of(store: Store, held: HeldUnit, description: ChainEntry | None, unit: str) -> Candidate:
    text = None if held.content_sha256 is None else store.content(held.content_sha256)
    if text is None:
        raise ReingestError(f"the bytes of {held.iri} are not in the content store")
    body = None
    if description is not None and description.content_sha256 is not None:
        stored = store.content(description.content_sha256)
        if stored is None:
            raise ReingestError(f"the description of {held.iri} is not in the content store")
        body = retargeted(parse_ntriples(stored), description.record_iri, held.iri, unit, local_now())
    return Candidate(EventKind.LAYER1_UNIT, text, record_iri=unit, description=body)


@contextmanager
def trial_store(kernel: Kernel, store: Store) -> Iterator[Store]:
    with tempfile.TemporaryDirectory(prefix="vartari-reingest-trial-") as scratch:
        root = Path(scratch)
        copy_store_files(store.files(), root)
        with open_store(root, kernel) as trial:
            yield trial


def reingest(
    kernel: Kernel, store: Store, store_path: Path, limit_s: float = DEFAULT_COMPILE_LIMIT_S
) -> ReingestResult:
    before = verified(store)
    units = held_units(store)
    if not before["ok"]:
        return ReingestResult(len(units), (), (), before, before, None)
    descriptions = descriptions_by_unit(store.entries())
    settled: dict[str | None, str] = {}
    outcomes: list[Reingested] = []
    skipped: list[Skipped] = []
    with kernel.time_limit(limit_s), ExitStack() as stack:
        trial: Store | None = None
        for held in units:
            twin = held.accepted_in or settled.get(held.content_sha256)
            if twin is not None:
                skipped.append(Skipped(held.iri, twin))
                continue
            unit = kernel.mint()
            candidate = candidate_of(store, held, descriptions.get(held.iri), unit)
            trial = trial or stack.enter_context(trial_store(kernel, store))
            tried = kernel.propose_batch(trial, (candidate,))
            if tried.verdict is not Verdict.ACCEPTED:
                state = str(store.state(held.iri).state)
                outcomes.append(Reingested(held.iri, None, str(tried.verdict), state, outcome_reasons(kernel, tried)))
                continue
            batch = kernel.propose_batch(store, (candidate,))
            state = store.state(unit).state
            outcomes.append(Reingested(held.iri, unit, str(batch.verdict), str(state), outcome_reasons(kernel, batch)))
            if state is RecordState.ACCEPTED:
                settled[held.content_sha256] = unit
    written = any(outcome.unit is not None for outcome in outcomes)
    validation = validated(kernel, store, store_path) if written else None
    return ReingestResult(len(units), tuple(outcomes), tuple(skipped), before, verified(store), validation)
