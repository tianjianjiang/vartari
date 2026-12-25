import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath

RUFF_GRAPH = (
    "uvx",
    "ruff@0.17.8",
    "analyze",
    "graph",
    "--preview",
    "--direction=dependents",
    "--detect-string-imports",
    "--min-dots=1",
)
RUN_FOR_THEIR_WHOLE_FOLDER = frozenset({"__init__.py", "__main__.py", "conftest.py"})
PYTEST_SETTINGS_BEFORE_PYPROJECT = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
)
PYTEST_SETTINGS_APPLIED_HERE = frozenset({"pythonpath", "testpaths"})
PLAIN_FOLDER = re.compile(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*")
SYMBOLIC_LINK_MODE = "120000 "
HIDDEN_READS = ".github/hidden_reads.json"
REACHES_CODE_WITHOUT_IMPORTS = ("__file__", "importlib", "pkgutil", "subprocess")

Dependents = dict[PurePosixPath, list[PurePosixPath]]


def output_of(*command: str, folder: str = ".") -> str:
    return subprocess.run(
        command, cwd=folder, check=True, stdout=subprocess.PIPE, encoding="utf-8"
    ).stdout


def paths_from(listing: str) -> list[PurePosixPath]:
    return [PurePosixPath(name) for name in listing.split("\0") if name]


def files_changed_by_the_merge() -> list[PurePosixPath]:
    output_of("git", "rev-parse", "--verify", "HEAD^2")
    return paths_from(
        output_of("git", "diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD")
    )


def dependents_in(project: str) -> Dependents:
    graph = json.loads(output_of(*RUFF_GRAPH, folder=project))
    dependents = {
        PurePosixPath(name): [PurePosixPath(importer) for importer in importers]
        for name, importers in graph.items()
    }
    tracked = paths_from(output_of("git", "ls-files", "-z", "*.py", folder=project))
    missing = sorted(set(tracked) - set(dependents))
    if missing:
        sys.exit(f"{project}: {missing[0]} is not in the import graph")
    return dependents


def changed_modules(project: str, dependents: Dependents) -> list[PurePosixPath]:
    modules = []
    for path in files_changed_by_the_merge():
        if not path.is_relative_to(project):
            sys.exit(f"{project}: changed file {path} is outside the project")
        module = path.relative_to(project)
        if module.name == "conftest.py" or module not in dependents:
            sys.exit(f"{project}: changed file {path} cannot be mapped to tests")
        modules.append(module)
    return modules


def affected_by(changed: list[PurePosixPath], dependents: Dependents):
    affected = set()
    pending = list(changed)
    while pending:
        module = pending.pop()
        if module in affected:
            continue
        affected.add(module)
        pending.extend(dependents[module])
        if module.name in RUN_FOR_THEIR_WHOLE_FOLDER:
            pending.extend(
                other for other in dependents if other.is_relative_to(module.parent)
            )
    return affected


def mirrored_test(module: PurePosixPath) -> PurePosixPath:
    folders = module.parent.parts
    if folders[:1] == ("src",):
        folders = folders[2:]
    return PurePosixPath("tests", *folders, f"test_{module.name}")


def is_test(module: PurePosixPath) -> bool:
    return module.name.startswith("test_") or module.name.endswith("_test.py")


def testpaths_of(project: str, dependents: Dependents) -> list[str]:
    for name in PYTEST_SETTINGS_BEFORE_PYPROJECT:
        if Path(project, name).exists():
            sys.exit(
                f"{project}: {name} overrides the pytest settings of pyproject.toml"
            )
    if any(
        entry.startswith(SYMBOLIC_LINK_MODE)
        for entry in output_of("git", "ls-files", "-s", "-z", folder=project).split(
            "\0"
        )
    ):
        sys.exit(f"{project}: a tracked symbolic link can lead into testpaths")
    settings = tomllib.loads(Path(project, "pyproject.toml").read_text("utf-8"))
    pytest_table = settings.get("tool", {}).get("pytest", {})
    pytest_settings = pytest_table.get("ini_options", {})
    for setting in sorted(pytest_table.keys() - {"ini_options"}):
        sys.exit(
            f"{project}: the pytest setting {setting} outside ini_options is not applied here"
        )
    for setting in sorted(pytest_settings.keys() - PYTEST_SETTINGS_APPLIED_HERE):
        sys.exit(
            f"{project}: the pytest setting {setting} can change what a full run collects"
        )
    folders = pytest_settings.get("testpaths", [])
    for folder in folders:
        if not PLAIN_FOLDER.fullmatch(folder) or not any(
            module.is_relative_to(folder) for module in dependents
        ):
            sys.exit(
                f"{project}: testpaths entry {folder} does not plainly name a folder with a tracked module"
            )
    return folders or ["."]


def reaches_code_without_imports(project: str, module: PurePosixPath) -> bool:
    text = Path(project, module).read_text(encoding="utf-8")
    return any(marker in text for marker in REACHES_CODE_WITHOUT_IMPORTS)


def tests_with_hidden_reads() -> dict[PurePosixPath, bool]:
    reads_changed = {}
    listed = json.loads(Path(HIDDEN_READS).read_text(encoding="utf-8"))
    for test, reads in listed.items():
        changed = ""
        for path in (test, *reads):
            pathspec = f":(glob){path}"
            if not output_of("git", "ls-files", "--", pathspec):
                sys.exit(f"{path} in {HIDDEN_READS} matches no tracked file")
            changed += output_of(
                "git", "diff", "--name-only", "HEAD^1", "HEAD", "--", pathspec
            )
        reads_changed[PurePosixPath(test)] = bool(changed)
    return reads_changed


def main() -> None:
    project = sys.argv[1]
    dependents = dependents_in(project)
    affected = affected_by(changed_modules(project, dependents), dependents)
    affected |= {mirrored_test(module) for module in affected}
    reads_changed = tests_with_hidden_reads()
    folders = testpaths_of(project, dependents)
    for module in sorted(filter(is_test, dependents)):
        if not any(module.is_relative_to(folder) for folder in folders):
            continue
        if reads_changed.get(
            PurePosixPath(project, module),
            module in affected or reaches_code_without_imports(project, module),
        ):
            print(module)


if __name__ == "__main__":
    main()
