import json
import os
import subprocess
import sys
from pathlib import Path

from tests.acceptance.support import ENGINE_DIR
from vartari import api

SESSION_HOME = Path.home()
VARTARI = (str(Path(sys.executable).with_name("vartari")),)


def vartari(argv: list[str], store: Path) -> tuple[int, dict]:
    environment = {key: value for key, value in os.environ.items() if key != api.STORE_ENV}
    environment["HOME"] = str(SESSION_HOME)
    completed = subprocess.run(
        [*VARTARI, *argv, "--store", str(store)],
        cwd=ENGINE_DIR,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = json.loads(completed.stdout) if completed.stdout.strip() else {}
    except json.JSONDecodeError:
        payload = {"stdout": completed.stdout}
    if completed.stderr.strip():
        payload = {**payload, "stderr": completed.stderr[-2000:]}
    return completed.returncode, payload
