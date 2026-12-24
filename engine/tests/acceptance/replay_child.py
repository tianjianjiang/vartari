import json
import os
import sys
import time
from pathlib import Path

from vartari import replay
from vartari.api import repository_root
from vartari.kernel.gate import Kernel

PAUSE_S = 3600.0


def pausing_at(point: str, step: int, marker: Path) -> replay.Pause:
    def pause(reached: str, number: int) -> None:
        if (reached, number) != (point, step):
            return
        marker.write_text(str(os.getpid()), encoding="utf-8")
        while True:
            time.sleep(PAUSE_S)

    return pause


def main(argv: list[str]) -> int:
    plan, store, point, step, marker = argv
    result = replay.run(
        Path(plan),
        Path(store),
        repository_root(Path.cwd()),
        Kernel.open,
        pause=pausing_at(point, int(step), Path(marker)),
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
