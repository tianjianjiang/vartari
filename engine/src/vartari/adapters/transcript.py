import os
from pathlib import Path

from vartari.adapters import SourceRead, claude_code, pi

INPUT_LOG_ENV = "VARTARI_INPUT_LOG"


def input_log_folder() -> Path | None:
    folder = os.environ.get(INPUT_LOG_ENV)
    return Path(folder) if folder else None


def read(path: Path) -> SourceRead:
    complete = claude_code.complete_lines(path)
    if pi.is_session(complete):
        return pi.read_complete(complete, input_log_folder())
    return claude_code.read_complete(complete)
