from pathlib import Path

from vartari.adapters import SourceRead, claude_code, pi


def read(path: Path) -> SourceRead:
    complete = claude_code.complete_lines(path)
    return pi.read_complete(complete) if pi.is_session(complete) else claude_code.read_complete(complete)
