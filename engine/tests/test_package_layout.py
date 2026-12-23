from pathlib import Path

import vartari

ENGINE_DIR = Path(__file__).resolve().parents[1]


def test_should_import_vartari_from_src_when_the_project_is_installed() -> None:
    package_dir = Path(vartari.__file__).resolve().parent
    assert package_dir == ENGINE_DIR / "src" / "vartari"
    assert (package_dir / "py.typed").is_file()
