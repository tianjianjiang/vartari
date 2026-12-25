from dataclasses import dataclass


class SourceError(ValueError):
    pass


@dataclass(frozen=True)
class SnapshotUse:
    content_address: str
    container_content_hash: str
    message_id: str
    origin: str
    source_kind: str | None


@dataclass(frozen=True)
class SourceUnit:
    container_id: str
    position: str
    observed_at: str
    channel: str
    text: str
    form: str | None = None
    activity: str | None = None
    replies_to: str | None = None
    informed_tool: str | None = None
    snapshot: SnapshotUse | None = None
    container_kind: str | None = None
    container_hash: str | None = None


@dataclass(frozen=True)
class SourceRead:
    source_system: str
    container_kind: str
    content_hash: str
    units: tuple[SourceUnit, ...]
    unclassified: tuple[str, ...]
    directories: tuple[str, ...] = ()
