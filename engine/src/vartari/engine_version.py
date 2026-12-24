import functools
import hashlib
import importlib.metadata
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

from vartari.kernel.hermit_client import HERMIT_JAR, JAVA_EXECUTABLE, classes_dir
from vartari.store.ledger import sqlite_library_version

ENGINE_SOURCE = Path(__file__).resolve().parent
JAVA_SOURCE_DIR = "kernel/java"
ENGINE_DISTRIBUTIONS = ("rdflib", "pyshacl", "owlrl", "pyparsing")
COMPILED_CLASS_PATTERN = "*.class"
Part = tuple[str, bytes]


def engine_files(source: Path) -> list[Path]:
    return sorted([*source.rglob("*.py"), *(source / JAVA_SOURCE_DIR).glob("*.java")])


def compiled_classes() -> list[Path]:
    return sorted(classes_dir().glob(COMPILED_CLASS_PATTERN))


def java_executable() -> str:
    found = shutil.which(JAVA_EXECUTABLE)
    return "" if found is None else str(Path(found).resolve())


def runtime_versions() -> dict[str, str]:
    versions = {name: importlib.metadata.version(name) for name in ENGINE_DISTRIBUTIONS}
    return {**versions, "python": sys.version, "sqlite": sqlite_library_version(), "java": java_executable()}


def file_parts(label: str, root: Path, files: list[Path]) -> Iterator[Part]:
    for path in files:
        yield f"{label}:{path.relative_to(root).as_posix()}", path.read_bytes()


def engine_parts(source: Path, jar: Path) -> Iterator[Part]:
    yield from file_parts("source", source, engine_files(source))
    yield "hermit-jar", jar.read_bytes()
    yield from file_parts("server-class", classes_dir(), compiled_classes())
    for name, version in runtime_versions().items():
        yield f"version:{name}", version.encode("utf-8")


def engine_sha256_of(source: Path, jar: Path) -> str:
    digest = hashlib.sha256()
    for label, data in engine_parts(source, jar):
        encoded = label.encode("utf-8")
        digest.update(f"{len(encoded)}:{len(data)}:".encode())
        digest.update(encoded)
        digest.update(data)
    return digest.hexdigest()


@functools.cache
def engine_sha256() -> str:
    return engine_sha256_of(ENGINE_SOURCE, HERMIT_JAR)
