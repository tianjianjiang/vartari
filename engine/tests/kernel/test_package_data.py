import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ENGINE_DIR = Path(__file__).resolve().parents[2]
WHEEL_JAVA_SOURCE = "vartari/kernel/java/HermitServer.java"


def test_should_ship_the_java_source_in_the_wheel_when_the_package_is_built(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("uv is needed to build the wheel and is not on PATH")
    completed = subprocess.run(
        [uv, "build", "--wheel", "--offline", "--out-dir", str(tmp_path)],
        cwd=ENGINE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    wheels = sorted(tmp_path.glob("vartari-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
        assert WHEEL_JAVA_SOURCE in names
        source = (ENGINE_DIR / "src" / WHEEL_JAVA_SOURCE).read_bytes()
        assert wheel.read(WHEEL_JAVA_SOURCE) == source
