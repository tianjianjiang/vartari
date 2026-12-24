from dataclasses import dataclass
from typing import Protocol

ClosedEdge = tuple[str, str, str]


@dataclass(frozen=True)
class ClosureChange:
    merged: frozenset[str] = frozenset()
    rows_touched: int = 0


class ClosureLookup(Protocol):
    def representative(self, term: str) -> str: ...

    def members(self, representative: str) -> list[str]: ...

    def closed_edges(self, term: str) -> list[ClosedEdge]: ...


class IdentityClosure:
    def representative(self, term: str) -> str:
        return term

    def members(self, representative: str) -> list[str]:
        return [representative]

    def closed_edges(self, term: str) -> list[ClosedEdge]:
        return []
