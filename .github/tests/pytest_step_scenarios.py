import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WORKFLOW = REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml"
PYTEST_STEP = "pytest"
ONTOLOGY_STEP = "ontology validate"
CHECK_STEP = "every job succeeded"
SELECTOR = ".github/select_affected_tests.py"
SHARD_PLUGIN = ".github/shard_tests.py"
HIDDEN_READS = ".github/hidden_reads.json"
VALIDATION_TEST = "tests/acceptance/test_validate_reads_engine_tbox.py"

PROJECT_TOML = (
    "[project]\n"
    'name = "sample"\n'
    'version = "0"\n'
    'requires-python = ">=3.12"\n'
    "dependencies = []\n"
    "[dependency-groups]\n"
    'dev = ["pytest==9.2.0"]\n'
)
DROPPED_VARIABLE_PREFIXES = ("GIT_", "PYTEST_")
DROPPED_UV_VARIABLES = frozenset(
    {
        "UV_BUILD_CONSTRAINT",
        "UV_CONSTRAINT",
        "UV_DEV",
        "UV_ENV_FILE",
        "UV_EXCLUDE",
        "UV_EXCLUDE_NEWER",
        "UV_FORK_STRATEGY",
        "UV_FROZEN",
        "UV_ISOLATED",
        "UV_LOCKED",
        "UV_NO_DEFAULT_GROUPS",
        "UV_NO_DEV",
        "UV_NO_GROUP",
        "UV_NO_INSTALL_LOCAL",
        "UV_NO_INSTALL_PROJECT",
        "UV_NO_INSTALL_WORKSPACE",
        "UV_NO_PROJECT",
        "UV_NO_SOURCES",
        "UV_NO_SOURCES_PACKAGE",
        "UV_NO_SYNC",
        "UV_ONLY_INSTALL_LOCAL",
        "UV_ONLY_INSTALL_PROJECT",
        "UV_ONLY_INSTALL_WORKSPACE",
        "UV_OVERRIDE",
        "UV_PRERELEASE",
        "UV_PROJECT",
        "UV_PROJECT_ENVIRONMENT",
        "UV_RESOLUTION",
        "UV_WORKING_DIR",
        "UV_WORKING_DIRECTORY",
    }
)
PASSING_TEST = "def test_passes():\n    assert True\n"
FAILING_TEST = "def test_fails():\n    assert False\n"
SRC_PROJECT_TOML = PROJECT_TOML + '[tool.pytest.ini_options]\npythonpath = ["src"]\n'
PULL_REQUEST = {"GITHUB_EVENT_NAME": "pull_request"}
COLLECT_ONLY = {"PYTEST_ADDOPTS": "--collect-only -q"}
VALIDATE_SCRIPT = {"ontology/validate.sh": "echo validated\n"}
ONTOLOGY_SKIPPED = (
    "skipped: the pull request changes no file under ontology/ or .github/"
)


def shard(index: int, count: int) -> dict[str, str]:
    return {"SHARD_INDEX": str(index), "SHARD_COUNT": str(count)}


def needs(**results: str) -> dict[str, str]:
    return {
        "NEEDS": json.dumps(
            {job: {"result": result} for job, result in results.items()}
        )
    }


@dataclass
class Scenario:
    name: str
    expected_exit: int
    expected_output: str = ""
    unexpected_output: str | None = None
    step: str = PYTEST_STEP
    files: dict[str, str] = field(default_factory=dict)
    locked_projects: tuple[str, ...] = ()
    files_after_lock: dict[str, str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    merged_change: dict[str, str | None] = field(default_factory=dict)
    fast_forward: bool = False
    own_tree: bool = False
    untracked: tuple[str, ...] = ()
    pytest_marker_on_path: bool = False
    step_environment: dict[str, str] = field(default_factory=dict)
    caller_environment: dict[str, str] = field(default_factory=dict)


SCENARIOS = [
    Scenario(
        name="no project, a Python script with no test",
        files={"scripts/tool.py": "VALUE = 1\n"},
        expected_exit=0,
        expected_output="0 tests: no uv.lock tracked",
    ),
    Scenario(
        name="no project, a file data/test_notes/readme.py that is no test",
        files={"data/test_notes/readme.py": "VALUE = 1\n"},
        expected_exit=0,
        expected_output="0 tests: no uv.lock tracked",
    ),
    Scenario(
        name="a pytest file with no project",
        files={"ontology/test_sample.py": PASSING_TEST},
        expected_exit=1,
        expected_output="ontology/test_sample.py",
    ),
    Scenario(
        name="a failing *_test.py file with no project",
        files={"ontology/sample_test.py": FAILING_TEST},
        expected_exit=1,
        expected_output="ontology/sample_test.py",
    ),
    Scenario(
        name="a conftest.py outside every project",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": PASSING_TEST,
            "tools/conftest.py": "VALUE = 1\n",
        },
        locked_projects=("engine",),
        expected_exit=1,
        expected_output="tools/conftest.py",
    ),
    Scenario(
        name="a passing project beside a failing test file outside it",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": PASSING_TEST,
            "ontology/test_sample.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        expected_exit=1,
        expected_output="ontology/test_sample.py",
    ),
    Scenario(
        name="a passing project",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a project whose tests fail",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="two projects, the first failing and the second passing",
        files={
            "a/pyproject.toml": PROJECT_TOML,
            "a/test_sample.py": FAILING_TEST,
            "b/pyproject.toml": PROJECT_TOML,
            "b/test_sample.py": PASSING_TEST,
        },
        locked_projects=("a", "b"),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="a passing project that reads stdin, then a failing project",
        files={
            "a/pyproject.toml": PROJECT_TOML
            + '[tool.pytest.ini_options]\naddopts = "-s"\n',
            "a/test_sample.py": (
                "import sys\n\n\ndef test_reads_stdin():\n    sys.stdin.read()\n"
            ),
            "b/pyproject.toml": PROJECT_TOML,
            "b/test_sample.py": FAILING_TEST,
        },
        locked_projects=("a", "b"),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="a project whose test imports a locked dependency",
        files={
            "engine/pyproject.toml": PROJECT_TOML.replace(
                "dependencies = []", 'dependencies = ["six==1.17.0"]'
            ),
            "engine/tests/test_sample.py": (
                "import six\n\n\ndef test_dependency():\n"
                '    assert six.__version__ == "1.17.0"\n'
            ),
        },
        locked_projects=("engine",),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a stale lock",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        files_after_lock={
            "engine/pyproject.toml": PROJECT_TOML.replace(
                "dependencies = []", 'dependencies = ["six==1.17.0"]'
            ),
        },
        expected_exit=1,
        expected_output="--locked",
    ),
    Scenario(
        name="a project with a lock and no test",
        files={"engine/pyproject.toml": PROJECT_TOML},
        locked_projects=("engine",),
        expected_exit=5,
        expected_output="no tests ran",
    ),
    Scenario(
        name="a passing project at the repository root",
        files={
            "pyproject.toml": PROJECT_TOML,
            "tests/test_sample.py": PASSING_TEST,
        },
        locked_projects=(".",),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a failing project at the repository root",
        files={
            "pyproject.toml": PROJECT_TOML,
            "tests/test_sample.py": FAILING_TEST,
        },
        locked_projects=(".",),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="a passing project in a folder whose name has a space",
        files={
            "my project/pyproject.toml": PROJECT_TOML,
            "my project/test_sample.py": PASSING_TEST,
        },
        locked_projects=("my project",),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a failing project in a folder whose name has a space",
        files={
            "my project/pyproject.toml": PROJECT_TOML,
            "my project/test_sample.py": FAILING_TEST,
        },
        locked_projects=("my project",),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="a passing project in a folder with a non-ASCII name",
        files={
            "café/pyproject.toml": PROJECT_TOML,
            "café/test_sample.py": PASSING_TEST,
        },
        locked_projects=("café",),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a project folder named eng* beside a failing test file in engine/",
        files={
            "eng*/pyproject.toml": PROJECT_TOML,
            "eng*/test_sample.py": PASSING_TEST,
            "engine/test_sample.py": FAILING_TEST,
        },
        locked_projects=("eng*",),
        expected_exit=1,
        expected_output="engine/test_sample.py",
    ),
    Scenario(
        name="a passing project in a folder whose name starts with a dash",
        files={
            "-dash/pyproject.toml": PROJECT_TOML,
            "-dash/test_sample.py": PASSING_TEST,
        },
        locked_projects=("-dash",),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a project whose lock lacks pytest, with another pytest on PATH",
        files={
            "engine/pyproject.toml": PROJECT_TOML.replace(
                'dev = ["pytest==9.2.0"]', "dev = []"
            ),
            "engine/test_sample.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        pytest_marker_on_path=True,
        expected_exit=1,
        expected_output="No module named pytest",
    ),
    Scenario(
        name="an untracked uv.lock beside a tracked test file",
        files={
            "ontology/pyproject.toml": PROJECT_TOML,
            "ontology/test_sample.py": PASSING_TEST,
        },
        locked_projects=("ontology",),
        untracked=("ontology/uv.lock",),
        expected_exit=1,
        expected_output="ontology/test_sample.py",
    ),
    Scenario(
        name="a changed module runs its mirrored test, its importers' tests and a test naming it in a string",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/src/sample/middle.py": "import sample.base\n",
            "engine/src/sample/top.py": "import sample.middle\n",
            "engine/tests/test_base.py": PASSING_TEST,
            "engine/tests/test_uses_top.py": "import sample.top\n\n\ndef test_imports():\n    assert sample.top\n",
            "engine/tests/test_command.py": 'COMMAND = ["-m", "sample.base"]\n\n\ndef test_command():\n    assert COMMAND\n',
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="3 passed",
    ),
    Scenario(
        name="a changed module runs the mirrored test of a module that imports it",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/src/sample/part/top.py": "import sample.base\n",
            "engine/tests/part/test_top.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a changed test file runs alone",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/tests/test_changed.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/tests/test_changed.py": "VALUE = 1\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a changed module that a conftest.py imports runs every test below that conftest.py",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/tests/part/conftest.py": "import sample.base\n",
            "engine/tests/part/test_a.py": PASSING_TEST,
            "engine/tests/part/deep/test_b.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="2 passed",
    ),
    Scenario(
        name="a changed module that a package's __init__.py imports runs the tests of the whole package",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/src/sample/__init__.py": "import sample.base\n",
            "engine/src/sample/other.py": "VALUE = 1\n",
            "engine/tests/test_imports_other.py": "import sample.other\n\n\ndef test_imports():\n    assert sample.other\n",
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a test that locates files by path always runs",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/tests/test_layout.py": "def test_layout():\n    assert __file__\n",
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a changed module that no test reaches",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="engine: 0 tests, the change affects none",
    ),
    Scenario(
        name="a changed uv.lock",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/uv.lock": "# changed\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="changed file engine/uv.lock cannot be mapped to tests",
    ),
    Scenario(
        name="a changed pyproject.toml",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/pyproject.toml": "# changed\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="changed file engine/pyproject.toml cannot be mapped to tests",
    ),
    Scenario(
        name="a changed conftest.py",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/tests/part/conftest.py": "VALUE = 1\n",
        },
        locked_projects=("engine",),
        merged_change={
            "engine/tests/part/conftest.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="changed file engine/tests/part/conftest.py cannot be mapped to tests",
    ),
    Scenario(
        name="a deleted module",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": None,
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="changed file engine/src/sample/base.py cannot be mapped to tests",
    ),
    Scenario(
        name="a module that a package's __main__.py imports runs the tests naming the package",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/src/sample/part/__init__.py": "",
            "engine/src/sample/part/__main__.py": "import sample.base\n",
            "engine/tests/test_command.py": 'COMMAND = ["-m", "sample.part"]\n\n\ndef test_command():\n    assert COMMAND\n',
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a test that starts a process always runs",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_child.py": "import subprocess\n\n\ndef test_child():\n    assert subprocess\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a renamed module",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": None,
            "engine/src/sample/renamed.py": "VALUE = 1\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="changed file engine/src/sample/base.py cannot be mapped to tests",
    ),
    Scenario(
        name="a changed file outside the project",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "ontology/memory.ttl": "changed\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="changed file ontology/memory.ttl is outside the project",
    ),
    Scenario(
        name="a tracked module that ruff leaves out of the import graph",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML
            + '[tool.ruff]\nexclude = ["hidden.py"]\n',
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            "engine/tests/hidden.py": "import sample.base\n",
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="tests/hidden.py is not in the import graph",
    ),
    Scenario(
        name="a selector that fails",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            ".github/select_affected_tests.py": "raise RuntimeError\n",
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: full run, the selector stopped with the message above",
    ),
    Scenario(
        name="a pull request whose checkout is not a merge commit",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        fast_forward=True,
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: full run, the selector stopped with the message above",
    ),
    Scenario(
        name="a push that changes one module",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/src/sample/base.py": "OTHER = 2\n",
        },
        expected_exit=1,
        expected_output="engine: full run, the event is not a pull request",
    ),
    Scenario(
        name="a test with listed reads does not run when none of them changed, though it starts a process",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/src/sample/read.py": "VALUE = 1\n",
            "engine/tests/test_base.py": PASSING_TEST,
            "engine/tests/test_listed.py": "import subprocess\nimport sample.base\n\n\ndef test_listed():\n    assert not subprocess\n",
            HIDDEN_READS: '{"engine/tests/test_listed.py": ["engine/src/sample/read.py"]}',
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a test with listed reads runs when one of them changed",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/read.py": "VALUE = 1\n",
            "engine/tests/test_listed.py": PASSING_TEST,
            "engine/tests/test_unrelated.py": FAILING_TEST,
            HIDDEN_READS: '{"engine/tests/test_listed.py": ["engine/src/**"]}',
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/read.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a test with listed reads runs when the test itself changed",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/read.py": "VALUE = 1\n",
            "engine/tests/test_listed.py": PASSING_TEST,
            "engine/tests/test_unrelated.py": FAILING_TEST,
            HIDDEN_READS: '{"engine/tests/test_listed.py": ["engine/src/**"]}',
        },
        locked_projects=("engine",),
        merged_change={"engine/tests/test_listed.py": "VALUE = 1\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a test file outside testpaths is not selected, as in a full run",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML + 'testpaths = ["tests"]\n',
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_base.py": PASSING_TEST,
            "engine/gates/test_gate.py": "import subprocess\n\nraise RuntimeError(subprocess)\n",
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="engine: only the affected tests:\ntests/test_base.py\n",
        unexpected_output="test_gate.py",
    ),
    Scenario(
        name="a testpaths entry that is not a folder",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML + 'testpaths = ["tes*"]\n',
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: testpaths entry tes* does not plainly name a folder with a tracked module",
    ),
    Scenario(
        name="a testpaths entry that names a folder by another path",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML
            + 'testpaths = ["src/../tests"]\n',
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="testpaths entry src/../tests does not plainly name a folder with a tracked module",
    ),
    Scenario(
        name="a changed test outside testpaths that a link inside it reaches",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML + 'testpaths = ["tests"]\n',
            "engine/tests/test_base.py": PASSING_TEST,
            "engine/other/test_linked.py": FAILING_TEST,
        },
        links={"engine/tests/link": "../other"},
        locked_projects=("engine",),
        merged_change={"engine/other/test_linked.py": "VALUE = 1\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: a tracked symbolic link can lead into testpaths",
    ),
    Scenario(
        name="a pytest setting that can change what a full run collects",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML
            + 'testpaths = ["tests"]\naddopts = "other"\n',
            "engine/tests/test_base.py": PASSING_TEST,
            "engine/other/test_outside.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/other/test_outside.py": "VALUE = 1\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: the pytest setting addopts can change what a full run collects",
    ),
    Scenario(
        name="a testpaths entry that is a pattern and also the name of a folder",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML + 'testpaths = ["t[a]"]\n',
            "engine/t[a]/test_base.py": PASSING_TEST,
            "engine/other/test_outside.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/other/test_outside.py": "VALUE = 1\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: testpaths entry t[a] does not plainly name a folder with a tracked module",
    ),
    Scenario(
        name="testpaths in the table tool.pytest",
        files={
            "engine/pyproject.toml": PROJECT_TOML
            + '[tool.pytest]\ntestpaths = ["tests"]\n',
            "engine/tests/test_base.py": FAILING_TEST,
            "engine/other/test_outside.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/other/test_outside.py": "VALUE = 1\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: the pytest setting testpaths outside ini_options is not applied here",
    ),
    Scenario(
        name="a pytest.ini that overrides testpaths",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML + 'testpaths = ["tests"]\n',
            "engine/pytest.ini": "[pytest]\n",
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_base.py": PASSING_TEST,
            "engine/other/test_unrelated.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine: pytest.ini overrides the pytest settings of pyproject.toml",
    ),
    Scenario(
        name="a listed test file that does not exist",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_unrelated.py": FAILING_TEST,
            HIDDEN_READS: '{"engine/tests/test_gone.py": ["engine/src/**"]}',
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="engine/tests/test_gone.py in .github/hidden_reads.json matches no tracked file",
    ),
    Scenario(
        name="a listed path that matches nothing",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/tests/test_listed.py": PASSING_TEST,
            "engine/tests/test_unrelated.py": FAILING_TEST,
            HIDDEN_READS: '{"engine/tests/test_listed.py": ["engine/src/**", "data/**"]}',
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        step_environment=PULL_REQUEST,
        expected_exit=1,
        expected_output="data/** in .github/hidden_reads.json matches no tracked file",
    ),
    Scenario(
        name="a push runs a test with listed reads that did not change",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/src/sample/base.py": "VALUE = 1\n",
            "engine/src/sample/read.py": "VALUE = 1\n",
            "engine/tests/test_listed.py": FAILING_TEST,
            HIDDEN_READS: '{"engine/tests/test_listed.py": ["engine/src/sample/read.py"]}',
        },
        locked_projects=("engine",),
        merged_change={"engine/src/sample/base.py": "OTHER = 2\n"},
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="the first of two shards runs the first test of a file",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": "def test_a():\n    assert True\n\n\ndef test_b():\n    assert False\n",
        },
        locked_projects=("engine",),
        step_environment=shard(0, 2),
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="the second of two shards runs the second test of the same file",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": "def test_a():\n    assert True\n\n\ndef test_b():\n    assert False\n",
        },
        locked_projects=("engine",),
        step_environment=shard(1, 2),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="a shard with no test",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": FAILING_TEST,
        },
        locked_projects=("engine",),
        step_environment=shard(1, 2),
        expected_exit=0,
        expected_output="1 deselected",
    ),
    Scenario(
        name="a project whose own options deselect every test, in a shard",
        files={
            "engine/pyproject.toml": PROJECT_TOML
            + '[tool.pytest.ini_options]\naddopts = "-k nothing"\n',
            "engine/tests/test_sample.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        step_environment=shard(0, 2),
        expected_exit=5,
        expected_output="1 deselected",
    ),
    Scenario(
        name="a shard index that is not below the shard count",
        files={
            "engine/pyproject.toml": PROJECT_TOML,
            "engine/tests/test_sample.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        step_environment=shard(2, 2),
        expected_exit=4,
        expected_output="shard index 2 is not below 2",
    ),
    Scenario(
        name="a shard with no test of the first project, then a failing project",
        files={
            "a/pyproject.toml": PROJECT_TOML,
            "a/test_a.py": PASSING_TEST,
            "b/pyproject.toml": PROJECT_TOML,
            "b/test_a.py": PASSING_TEST,
            "b/test_b.py": FAILING_TEST,
        },
        locked_projects=("a", "b"),
        step_environment=shard(1, 2),
        expected_exit=1,
        expected_output="1 failed",
    ),
    Scenario(
        name="a project with a lock and no test, in the last shard",
        files={"engine/pyproject.toml": PROJECT_TOML},
        locked_projects=("engine",),
        step_environment=shard(1, 2),
        expected_exit=5,
        expected_output="no tests ran",
    ),
    Scenario(
        name="a selection is split over the shards",
        files={
            "engine/pyproject.toml": SRC_PROJECT_TOML,
            "engine/tests/test_a_unrelated.py": FAILING_TEST,
            "engine/tests/test_b.py": FAILING_TEST,
            "engine/tests/test_c.py": PASSING_TEST,
        },
        locked_projects=("engine",),
        merged_change={
            "engine/tests/test_b.py": "VALUE = 1\n",
            "engine/tests/test_c.py": "VALUE = 1\n",
        },
        step_environment={**PULL_REQUEST, **shard(1, 2)},
        expected_exit=0,
        expected_output="1 passed",
    ),
    Scenario(
        name="a pull request that changes nothing under ontology/ or .github/",
        step=ONTOLOGY_STEP,
        files=VALIDATE_SCRIPT,
        merged_change={"engine/ontology/base.py": "VALUE = 1\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output=ONTOLOGY_SKIPPED,
    ),
    Scenario(
        name="a pull request that changes a file under ontology/",
        step=ONTOLOGY_STEP,
        files=VALIDATE_SCRIPT,
        merged_change={"ontology/fixtures/example.ttl": "changed\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="validated",
    ),
    Scenario(
        name="a pull request that deletes a file under ontology/",
        step=ONTOLOGY_STEP,
        files={**VALIDATE_SCRIPT, "ontology/memory.ttl": "text\n"},
        merged_change={"ontology/memory.ttl": None},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="validated",
    ),
    Scenario(
        name="a pull request that changes a file under .github/",
        step=ONTOLOGY_STEP,
        files=VALIDATE_SCRIPT,
        merged_change={".github/workflows/ci.yml": "changed\n"},
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="validated",
    ),
    Scenario(
        name="a push that changes nothing under ontology/",
        step=ONTOLOGY_STEP,
        files=VALIDATE_SCRIPT,
        merged_change={"engine/base.py": "VALUE = 1\n"},
        expected_exit=0,
        expected_output="validated",
    ),
    Scenario(
        name="ontology validate on a checkout that is not a merge commit",
        step=ONTOLOGY_STEP,
        files=VALIDATE_SCRIPT,
        merged_change={"engine/base.py": "VALUE = 1\n"},
        fast_forward=True,
        step_environment=PULL_REQUEST,
        expected_exit=0,
        expected_output="validated",
    ),
    Scenario(
        name="ontology validate when git fails",
        step=ONTOLOGY_STEP,
        files=VALIDATE_SCRIPT,
        merged_change={"engine/base.py": "VALUE = 1\n"},
        step_environment={**PULL_REQUEST, "GIT_DIR": "/nonexistent/missing"},
        expected_exit=0,
        expected_output="validated",
    ),
    Scenario(
        name="ontology validate that fails",
        step=ONTOLOGY_STEP,
        files={"ontology/validate.sh": "exit 1\n"},
        expected_exit=1,
    ),
    Scenario(
        name="every job succeeded",
        step=CHECK_STEP,
        step_environment=needs(lint="success", scenarios="success", pytest="success"),
        expected_exit=0,
        expected_output="pytest: success",
    ),
    Scenario(
        name="a job failed",
        step=CHECK_STEP,
        step_environment=needs(lint="success", scenarios="success", pytest="failure"),
        expected_exit=1,
        expected_output="pytest: failure",
    ),
    Scenario(
        name="a job was cancelled",
        step=CHECK_STEP,
        step_environment=needs(lint="cancelled", scenarios="success", pytest="success"),
        expected_exit=1,
        expected_output="lint: cancelled",
    ),
    Scenario(
        name="a job was skipped because the scenarios failed",
        step=CHECK_STEP,
        step_environment=needs(lint="success", scenarios="failure", pytest="skipped"),
        expected_exit=1,
        expected_output="pytest: skipped",
    ),
    Scenario(
        name="a job was skipped and no job failed",
        step=CHECK_STEP,
        step_environment=needs(lint="success", scenarios="success", pytest="skipped"),
        expected_exit=1,
        expected_output="pytest: skipped",
    ),
    Scenario(
        name="git fails",
        own_tree=True,
        step_environment={"GIT_DIR": "/nonexistent/missing"},
        expected_exit=128,
    ),
    Scenario(
        name="this repository's own tree, collect only",
        own_tree=True,
        step_environment=COLLECT_ONLY,
        expected_exit=0,
    ),
    Scenario(
        name="this repository's own tree, caller GIT_DIR and GIT_WORK_TREE missing, collect only",
        own_tree=True,
        caller_environment={
            "GIT_DIR": "/nonexistent/missing",
            "GIT_WORK_TREE": "/nonexistent/missing",
        },
        step_environment=COLLECT_ONLY,
        expected_exit=0,
    ),
    Scenario(
        name="this repository's own tree, a changed module that the validation test does not read, collect only",
        own_tree=True,
        merged_change={"engine/src/vartari/store/chain.py": "\n"},
        step_environment={**PULL_REQUEST, **COLLECT_ONLY},
        expected_exit=0,
        expected_output="engine: only the affected tests",
        unexpected_output=VALIDATION_TEST,
    ),
    Scenario(
        name="this repository's own tree, a changed module that the validation test reads, collect only",
        own_tree=True,
        merged_change={"engine/src/vartari/ontology.py": "\n"},
        step_environment={**PULL_REQUEST, **COLLECT_ONLY},
        expected_exit=0,
        expected_output=f"\n{VALIDATION_TEST}\n",
    ),
]


def read_step_script(workflow: Path, step_name: str) -> str:
    lines = workflow.read_text(encoding="utf-8").splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.strip() != f"- name: {step_name}":
            continue
        indent = len(line) - len(line.lstrip(" "))
        run_line = lines[index + 1].rstrip("\n")
        if run_line != " " * (indent + 2) + "run: |":
            raise SystemExit(f"step {step_name!r}: expected 'run: |', got {run_line!r}")
        block_indent = " " * (indent + 4)
        body = []
        for block_line in lines[index + 2 :]:
            if block_line.startswith(block_indent):
                body.append(block_line[len(block_indent) :])
            elif block_line.strip() == "":
                body.append("\n")
            else:
                break
        return "".join(body).rstrip("\n") + "\n"
    raise SystemExit(f"step {step_name!r} not found in {workflow}")


def copy_own_tree(destination: Path, environment: dict[str, str]) -> None:
    listing = subprocess.run(
        ["git", "-C", str(REPOSITORY_ROOT), "ls-files", "-z"],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for relative in filter(None, listing.split("\0")):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPOSITORY_ROOT / relative, target)


def write_files(destination: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def merge_change(
    repository: Path,
    change: dict[str, str | None],
    merge_mode: str,
    environment: dict[str, str],
) -> None:
    def git(*arguments: str) -> None:
        identity = ("-c", "user.name=scenario", "-c", "user.email=scenario@invalid")
        subprocess.run(
            ["git", "-C", str(repository), *identity, *arguments],
            env=environment,
            check=True,
        )

    git("commit", "--quiet", "--message=base")
    git("switch", "--quiet", "--create", "change")
    for relative, appended in change.items():
        target = repository / relative
        if appended is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as opened:
            opened.write(appended)
    git("add", "-A")
    git("commit", "--quiet", "--message=change")
    git("switch", "--quiet", "main")
    git("merge", "--quiet", merge_mode, "--message=merge", "change")


def build_repository(
    scenario: Scenario, repository: Path, environment: dict[str, str]
) -> None:
    repository.mkdir()
    subprocess.run(
        ["git", "-c", "init.defaultBranch=main", "init", "--quiet", str(repository)],
        env=environment,
        check=True,
    )
    if scenario.own_tree:
        copy_own_tree(repository, environment)
    write_files(
        repository,
        {
            name: (REPOSITORY_ROOT / name).read_text("utf-8")
            for name in (SELECTOR, SHARD_PLUGIN)
        },
    )
    if not scenario.own_tree:
        write_files(repository, {HIDDEN_READS: "{}"})
    write_files(repository, scenario.files)
    for project in scenario.locked_projects:
        subprocess.run(
            ["uv", "lock", "--quiet"],
            cwd=repository / project,
            env=environment,
            check=True,
        )
    write_files(repository, scenario.files_after_lock)
    for relative, target in scenario.links.items():
        (repository / relative).symlink_to(target)
    subprocess.run(
        ["git", "-C", str(repository), "add", "-A"], env=environment, check=True
    )
    for relative in scenario.untracked:
        subprocess.run(
            ["git", "-C", str(repository), "rm", "--cached", "--quiet", relative],
            env=environment,
            check=True,
        )
    if scenario.merged_change:
        merge_mode = "--ff-only" if scenario.fast_forward else "--no-ff"
        merge_change(repository, scenario.merged_change, merge_mode, environment)


def write_pytest_marker(directory: Path, marker: Path) -> None:
    directory.mkdir()
    executable = directory / "pytest"
    executable.write_text(f'#!/bin/sh\n: > "{marker}"\n', encoding="utf-8")
    executable.chmod(0o755)


def isolated_environment(caller: dict[str, str], temporary: Path) -> dict[str, str]:
    inherited = {
        name: value
        for name, value in caller.items()
        if not name.startswith(DROPPED_VARIABLE_PREFIXES)
        and name not in DROPPED_UV_VARIABLES
    }
    return {
        **inherited,
        "TMPDIR": str(temporary),
        "GITHUB_EVENT_NAME": "push",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def run_step(step_file: Path, repository: Path, environment: dict[str, str]):
    return subprocess.run(
        ["bash", "-e", str(step_file)],
        check=False,
        cwd=repository,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def matrix_shard_count(workflow: Path) -> int:
    shards = re.search(
        r"^ +shard: \[(.+)\]$", workflow.read_text(encoding="utf-8"), re.MULTILINE
    )
    if shards is None:
        raise SystemExit(f"no shard matrix found in {workflow}")
    return len(shards[1].split(","))


def collected_tests(output: str) -> Counter[str]:
    return Counter(re.findall(r"^\S+\.py::.+$", output, re.MULTILINE))


def problem_of_the_shards(
    step_file: Path, repository: Path, environment: dict[str, str], count: int
) -> str | None:
    build_repository(
        Scenario(name="", expected_exit=0, own_tree=True), repository, environment
    )
    in_shards: Counter[str] = Counter()
    for index in range(count):
        result = run_step(
            step_file,
            repository,
            {**environment, **COLLECT_ONLY, **shard(index, count)},
        )
        if result.returncode != 0:
            return f"shard {index + 1} exited {result.returncode}:\n{result.stdout}"
        in_shards += collected_tests(result.stdout)
    without_shards: Counter[str] = Counter()
    for lock in sorted(repository.glob("**/uv.lock")):
        without_shards += collected_tests(
            subprocess.run(
                ["uv", "run", "--locked", "python", "-m", "pytest"],
                cwd=lock.parent,
                env={**environment, **COLLECT_ONLY},
                check=True,
                stdout=subprocess.PIPE,
                text=True,
            ).stdout
        )
    print(f"{without_shards.total()} tests collected without shards")
    if not without_shards:
        return "nothing collected without shards"
    missing = sorted(without_shards - in_shards)
    surplus = sorted(in_shards - without_shards)
    if missing or surplus:
        return (
            f"in no shard: {missing[:5]}, in two shards or not collected: {surplus[:5]}"
        )
    return None


def main() -> int:
    workflow = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_WORKFLOW
    steps = {
        name: read_step_script(workflow, name)
        for name in (PYTEST_STEP, ONTOLOGY_STEP, CHECK_STEP)
    }
    for name, step in steps.items():
        digest = hashlib.sha256(step.encode()).hexdigest()
        print(f"step {name!r} from {workflow}, sha256 {digest}")
    shard_count = matrix_shard_count(workflow)
    if not SCENARIOS:
        print("no scenarios defined")
        return 1
    failures = 0
    with tempfile.TemporaryDirectory() as scratch:
        step_files = {name: Path(scratch) / f"{name}.sh" for name in steps}
        for name, step in steps.items():
            step_files[name].write_text(step, encoding="utf-8")
        temporary = Path(scratch) / "tmp"
        temporary.mkdir()
        for number, scenario in enumerate(SCENARIOS, start=1):
            caller = {**os.environ, **scenario.caller_environment}
            environment = isolated_environment(caller, temporary)
            repository = Path(scratch) / f"scenario-{number:02d}"
            build_repository(scenario, repository, environment)
            step_environment = {**environment, **scenario.step_environment}
            marker = Path(scratch) / f"marker-{number:02d}"
            if scenario.pytest_marker_on_path:
                directory = Path(scratch) / f"path-{number:02d}"
                write_pytest_marker(directory, marker)
                step_environment["PATH"] = (
                    f"{directory}{os.pathsep}{step_environment['PATH']}"
                )
            result = run_step(step_files[scenario.step], repository, step_environment)
            marker_ran = marker.exists()
            passed = (
                result.returncode == scenario.expected_exit
                and scenario.expected_output in result.stdout
                and (
                    scenario.unexpected_output is None
                    or scenario.unexpected_output not in result.stdout
                )
                and not marker_ran
            )
            verdict = "PASS" if passed else "FAIL"
            print(
                f"{verdict} {number:02d} {scenario.name}: "
                f"expected exit {scenario.expected_exit}, got {result.returncode}"
            )
            if not passed:
                failures += 1
                print(f"  expected output to contain {scenario.expected_output!r}")
                if marker_ran:
                    print("  the pytest on PATH outside the project ran")
                for line in result.stdout.splitlines()[-8:]:
                    print(f"  | {line}")
        shards_problem = problem_of_the_shards(
            step_files[PYTEST_STEP],
            Path(scratch) / "shards",
            isolated_environment(dict(os.environ), temporary),
            shard_count,
        )
    print(f"{len(SCENARIOS) - failures} of {len(SCENARIOS)} scenarios passed")
    verdict = "FAIL" if shards_problem else "PASS"
    print(
        f"{verdict} each test of this repository is in exactly one of {shard_count} shards"
    )
    if shards_problem:
        print(shards_problem)
    return 1 if failures or shards_problem else 0


if __name__ == "__main__":
    sys.exit(main())
