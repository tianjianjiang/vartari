import os
import shutil
from pathlib import Path

import pytest

import vartari.kernel
from vartari.hashing import file_sha256
from vartari.kernel import hermit_client
from vartari.kernel.hermit_client import (
    CACHE_DIR_ENV,
    HERMIT_JAR_SHA256,
    JAVA_RELEASE,
    JAVA_SOURCE,
    SERVER_CLASS,
    classes_key,
    compile_classes,
    default_cache_root,
    ensure_compiled,
)

CACHE_KEY_DIGITS = 16


def copied_source(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(JAVA_SOURCE, directory / JAVA_SOURCE.name))


def test_should_find_the_java_source_beside_the_kernel_package() -> None:
    package_dir = Path(vartari.kernel.__file__).resolve().parent
    assert JAVA_SOURCE == package_dir / "java" / f"{SERVER_CLASS}.java"
    assert JAVA_SOURCE.is_file()


def test_should_default_to_the_user_cache_when_no_cache_dir_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CACHE_DIR_ENV, raising=False)
    assert default_cache_root() == Path.home() / ".cache" / "vartari"


def test_should_key_the_classes_by_source_hash_jar_hash_and_release() -> None:
    expected = f"{file_sha256(JAVA_SOURCE)[:CACHE_KEY_DIGITS]}-{HERMIT_JAR_SHA256[:CACHE_KEY_DIGITS]}-{JAVA_RELEASE}"
    assert classes_key(JAVA_SOURCE) == expected


def test_should_compile_the_hermit_server_into_a_hash_keyed_cache_when_none_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CACHE_DIR_ENV, str(tmp_path / "cache"))
    classes_dir = ensure_compiled()
    assert classes_dir == tmp_path / "cache" / "hermit" / classes_key(JAVA_SOURCE)
    assert (classes_dir / f"{SERVER_CLASS}.class").is_file()
    assert sorted(path.name for path in classes_dir.parent.iterdir()) == [classes_dir.name]


def test_should_reuse_the_cached_classes_when_the_source_is_unchanged(tmp_path: Path) -> None:
    first = ensure_compiled(JAVA_SOURCE, tmp_path)
    compiled_ns = (first / f"{SERVER_CLASS}.class").stat().st_mtime_ns
    second = ensure_compiled(JAVA_SOURCE, tmp_path)
    assert second == first
    assert (second / f"{SERVER_CLASS}.class").stat().st_mtime_ns == compiled_ns


def test_should_recompile_when_the_java_source_bytes_change_even_with_an_older_mtime(tmp_path: Path) -> None:
    source = copied_source(tmp_path / "source")
    first = ensure_compiled(source, tmp_path / "cache")
    source.write_bytes(source.read_bytes() + b"\n")
    os.utime(source, (0, 0))
    second = ensure_compiled(source, tmp_path / "cache")
    assert second != first
    assert (second / f"{SERVER_CLASS}.class").is_file()
    assert sorted(path.name for path in second.parent.iterdir()) == sorted([first.name, second.name])


def test_should_keep_the_concurrent_winner_and_drop_its_staging_dir_when_another_run_compiled_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "hermit" / classes_key(JAVA_SOURCE)

    def racing_javac(source: Path, out_dir: Path) -> None:
        compile_classes(source, out_dir)
        compile_classes(source, target)
        (target / "marker").write_text("winner", encoding="utf-8")

    monkeypatch.setattr(hermit_client, "compile_classes", racing_javac)
    assert ensure_compiled(JAVA_SOURCE, tmp_path) == target
    assert (target / "marker").read_text(encoding="utf-8") == "winner"
    assert sorted(path.name for path in target.parent.iterdir()) == [target.name]


def test_should_raise_and_drop_its_staging_dir_when_the_cache_entry_holds_no_classes(tmp_path: Path) -> None:
    target = tmp_path / "hermit" / classes_key(JAVA_SOURCE)
    target.mkdir(parents=True)
    (target / "marker").write_text("broken", encoding="utf-8")
    with pytest.raises(OSError):
        ensure_compiled(JAVA_SOURCE, tmp_path)
    assert sorted(path.name for path in target.parent.iterdir()) == [target.name]
