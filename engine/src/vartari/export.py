import ctypes
import errno
import json
import os
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path

from vartari.api import entry_json
from vartari.store.chain import ChainEntry, EventKind, VerifyResult
from vartari.store.ledger import Ledger
from vartari.store.states import GATED_KINDS, RecordState, derive_states
from vartari.store.store import StoreError, read_only_ledger

MACOS_RENAME_EXCL = 0x4
LINUX_RENAME_NOREPLACE = 0x1
LINUX_AT_FDCWD = -100
EXCLUSIVE_RENAME_UNSUPPORTED = frozenset({errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS})


def accepted_view(ledger: Ledger) -> dict[str, object]:
    entries = ledger.entries()
    accepted = {
        iri for iri, derived in derive_states(entries, ledger.content).items() if derived.state is RecordState.ACCEPTED
    }
    concerning = [entry for entry in entries if accepted & {entry.record_iri, *entry.refs}]
    seq, hash_ = ledger.tip()
    return {
        "tip": {"seq": seq, "hash": hash_},
        "records": records_json(ledger, concerning, accepted),
        "entries": [entry_json(entry) for entry in concerning],
    }


def records_json(ledger: Ledger, entries: Sequence[ChainEntry], accepted: set[str]) -> list[dict[str, object]]:
    descriptions: dict[str, list[str | None]] = {}
    for entry in entries:
        if entry.kind is EventKind.UNIT_DESCRIPTION:
            descriptions.setdefault(entry.refs[0], []).append(text_of(ledger, entry))
    return [
        {
            "iri": entry.record_iri,
            "kind": str(entry.kind),
            "content": text_of(ledger, entry),
            "descriptions": descriptions.get(entry.record_iri, []),
        }
        for entry in entries
        if entry.kind in GATED_KINDS and entry.record_iri in accepted
    ]


def text_of(ledger: Ledger, entry: ChainEntry) -> str | None:
    content = None if entry.content_sha256 is None else ledger.content(entry.content_sha256)
    return None if content is None else content.decode("utf-8")


def write_new_file(target: Path, payload: dict[str, object]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        publish(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def publish(temporary: Path, target: Path) -> None:
    try:
        os.link(temporary, target)
    except OSError as error:
        if linked(temporary, target):
            return
        if isinstance(error, FileExistsError):
            raise
        rename_new(temporary, target)


def linked(temporary: Path, target: Path) -> bool:
    try:
        made, source = os.lstat(target), os.stat(temporary)
        same_file = stat.S_ISREG(made.st_mode) and (made.st_dev, made.st_ino) == (source.st_dev, source.st_ino)
        return same_file and target.read_bytes() == temporary.read_bytes()
    except OSError:
        return False


def rename_new(source: Path, target: Path) -> None:
    try:
        rename_exclusive(source, target)
    except OSError as error:
        if error.errno not in EXCLUSIVE_RENAME_UNSUPPORTED:
            raise
        rename_over_own_placeholder(source, target)


def rename_over_own_placeholder(source: Path, target: Path) -> None:
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    placeholder = os.fstat(descriptor)
    os.close(descriptor)
    try:
        os.rename(source, target)
    except BaseException:
        remove_own_placeholder(target, placeholder)
        raise


def remove_own_placeholder(target: Path, placeholder: os.stat_result) -> None:
    try:
        current = os.lstat(target)
    except FileNotFoundError:
        return
    if (current.st_dev, current.st_ino, current.st_size) == (placeholder.st_dev, placeholder.st_ino, 0):
        target.unlink()


def rename_exclusive(source: Path, target: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    names = os.fsencode(source), os.fsencode(target)
    if hasattr(libc, "renamex_np"):
        result = libc.renamex_np(*names, ctypes.c_uint(MACOS_RENAME_EXCL))
    elif hasattr(libc, "renameat2"):
        result = libc.renameat2(
            LINUX_AT_FDCWD, names[0], LINUX_AT_FDCWD, names[1], ctypes.c_uint(LINUX_RENAME_NOREPLACE)
        )
    else:
        raise OSError(errno.ENOSYS, "no exclusive rename in the C library", str(target))
    if result != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(target))


def lies_under(target: Path, root: Path) -> bool:
    return any(parent.exists() and parent.samefile(root) for parent in target.resolve().parents)


def export_store(root: Path, target: Path) -> tuple[VerifyResult, dict[str, object] | None]:
    with read_only_ledger(root) as (verified, ledger):
        if lies_under(target, root):
            raise StoreError(f"{target} is inside the store; write the export outside it")
        if not verified.ok:
            return verified, None
        view = accepted_view(ledger)
    write_new_file(target, view)
    summary = {
        "output": str(target),
        "records": len(view["records"]),
        "entries": len(view["entries"]),
        "tip": view["tip"],
    }
    return verified, summary
