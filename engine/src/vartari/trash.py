import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

TRASH_COMMAND = Path("/usr/bin/trash")
FALLBACK_PREFIX = "vartari-trash-"
TRASH_TIMEOUT_S = 60

TrashMover = Callable[[Path], None]


class TrashError(OSError):
    pass


def move_to_scratch_folder(path: Path) -> None:
    folder = Path(tempfile.mkdtemp(prefix=FALLBACK_PREFIX))
    shutil.move(path, folder / path.name)
    sys.stderr.write(f"{TRASH_COMMAND} is absent; moved {path} into {folder}\n")


def whereabouts(path: Path) -> str:
    return f"{path} is still in place" if os.path.lexists(path) else f"{path} is no longer in place"


def system_trash(path: Path, command: Path = TRASH_COMMAND) -> None:
    if not command.exists():
        move_to_scratch_folder(path)
        return
    try:
        finished = subprocess.run(
            [str(command), str(path)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=TRASH_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise TrashError(f"{command} timed out; {whereabouts(path)}") from error
    if finished.returncode != 0:
        raise TrashError(f"{command} failed: {finished.stderr.strip()}; {whereabouts(path)}")
    if path.exists():
        raise TrashError(f"{command} reported success but {path} is still in place")
