from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from vartari.store.chain import ChainEntry
from vartari.store.closure import ClosureChange, ClosureLookup
from vartari.store.ntriples import Triple
from vartari.store.states import SEARCHABLE_STATES, RecordState

NOTHING_APPLIED_SEQ = -1


class ContentReader(Protocol):
    def content(self, sha256: str) -> bytes | None: ...


class Index(Protocol):
    def _apply(self, entry: ChainEntry, body: bytes | None) -> None: ...

    def applied_seq(self) -> int: ...

    def checkpoint(self) -> bool: ...

    def _rebuild(self, entries: Sequence[ChainEntry], content: ContentReader) -> None: ...

    def files(self) -> list[Path]: ...

    def lexical(
        self,
        query: str,
        k: int,
        states: frozenset[RecordState] = SEARCHABLE_STATES,
        session_prefix: str | None = None,
    ) -> list[str]: ...

    def neighbourhood(self, iri: str, hops: int = 1) -> list[str]: ...

    def match(self, s: str | None, p: str | None, o: str | None, states: frozenset[RecordState]) -> list[Triple]: ...

    def accepted_triples(self) -> list[Triple]: ...

    def _tentative_closure(
        self, record_iris: Sequence[str]
    ) -> AbstractContextManager[tuple[ClosureLookup, ClosureChange]]: ...

    def close(self) -> None: ...


IndexFactory = Callable[[Path, int], Index]
