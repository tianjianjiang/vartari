"""The live-store answers gate, run whole on a synthetic store and synthetic expected answers.

No file of any real session is read: the store is built in the test and the expected answers are written from it.
"""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import rdflib
from rdflib import Namespace, URIRef
from rdflib.namespace import PROV

from gates.live_store_answers.expected_answers import EXPECTED_ANSWERS_ENV
from gates.live_store_answers.live_store_copy import LIVE_STORE_COPY_ENV
from tests.acceptance.conftest import git_repository
from tests.acceptance.support import ENGINE_DIR, batch, new_iri, propose, situation, typing
from vartari import api
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.store import Store

DEV = Namespace("https://w3id.org/vartari/development#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
GIST = Namespace("https://w3id.org/semanticarts/ns/ontology/gist/")
FORGE = Namespace("https://forgefed.org/ns#")
SESSION_ID = "s-synthetic-gate"
GATE = (sys.executable, "-m", "gates.live_store_answers")
QUERY_PREFIXES = (
    "PREFIX om: <https://w3id.org/vartari/ontology#>\n"
    f"PREFIX prov: <{PROV}>\nPREFIX dev: <{DEV}>\nPREFIX gist: <{GIST}>\n"
)
LATEST = "FILTER NOT EXISTS { ?later om:hasEarlierVersion ?assertion . }"
CLOSED = (
    "?closure om:relationshipType dev:completesTask ; om:relationshipObject ?task ; om:channel om:userChannel . "
    "FILTER NOT EXISTS { ?laterClosure om:hasEarlierVersion ?closure . }"
)
GOALS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType dev:hasGoal ; "
    f"om:channel om:userChannel . {LATEST} }}"
)
CURRENT_TASKS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType dev:hasTask ; "
    f"om:relationshipObject ?task . {LATEST} FILTER NOT EXISTS {{ {CLOSED} }} }}"
)
COMPLETED_TASKS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType dev:completesTask ; "
    f"om:channel om:userChannel . {LATEST} }}"
)
RULES_QUERY = f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType dev:hasRule . {LATEST} }}"
LOCATION_QUERY = f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ ?assertion om:relationshipType prov:atLocation . }}"
NEXT_TASKS_QUERY = (
    f"{QUERY_PREFIXES}SELECT ?assertion WHERE {{ "
    "?assertion om:relationshipType dev:hasTask ; om:relationshipObject ?task . "
    f"FILTER NOT EXISTS {{ {CLOSED} }} "
    "FILTER NOT EXISTS { ?order om:relationshipType gist:precedesDirectly ; om:relationshipSubject ?earlier ; "
    "om:relationshipObject ?task ; om:channel om:userChannel . "
    "FILTER NOT EXISTS { ?laterOrder om:hasEarlierVersion ?order . } "
    "?earlierTask om:relationshipType dev:hasTask ; om:relationshipObject ?earlier . "
    "FILTER NOT EXISTS { ?laterEarlierTask om:hasEarlierVersion ?earlierTask . } "
    "FILTER NOT EXISTS { ?earlierClosure om:relationshipType dev:completesTask ; om:relationshipObject ?earlier ; "
    "om:channel om:userChannel . FILTER NOT EXISTS { ?laterEarlierClosure om:hasEarlierVersion ?earlierClosure . } } } }"
)
UNWRITTEN_RULE = {
    "part": "a rule that no unit states",
    "reason": "synthetic: left unwritten so that the gate reports one measured miss",
}
MEASURED_MISS_CHECK = "test_should_answer_the_resume_question_by_a_typed_query_through_the_cli"
EXACT_ANSWER_CHECK = "test_should_answer_the_resume_question_with_exactly_its_expected_assertion_iris"


@pytest.fixture(scope="module")
def kernel() -> Iterator[Kernel]:
    with Kernel.open() as opened:
        yield opened


def unit(
    kernel: Kernel, store: Store, repository: Path, text: str, channel: str, responds_to: str | None = None
) -> str:
    result = api.propose_text(kernel, store, text, channel, repository, SESSION_ID, responds_to=responds_to)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    [record] = result.records
    return record


def accepted(kernel: Kernel, store: Store, what: str, *graphs: rdflib.Graph) -> None:
    result = propose(kernel, store, batch(*graphs))
    assert result.verdict is Verdict.ACCEPTED, (what, result.to_json())


def by_user(assertion: str, source: str, relation: URIRef, target: str, previous: str | None = None) -> rdflib.Graph:
    return situation(assertion, [source], relation, api.STORE_USER_IRI, URIRef(target), previous=previous)


def question(
    key: str, typed_query: str, quotes: dict[str, str], excluded: list[str], expected: list[str], misses: list[dict]
) -> dict:
    return {
        "key": key,
        "typed_query": typed_query,
        "miss_reason": "",
        "source_units": sorted(quotes),
        "excluded_units": excluded,
        "quotes": quotes,
        "write_side_misses": misses,
        "expected_assertions": expected,
    }


def synthetic_questions(kernel: Kernel, root: Path, repository: Path) -> list[dict]:
    with api.open_store(root, kernel) as store:
        units = {
            "goal proposal": unit(
                kernel, store, repository, "Proposed goal: the notes answer without the plan file. Agree?", "model"
            ),
            "research": unit(kernel, store, repository, "research the vocabulary for the order of tasks", "user"),
            "build": unit(kernel, store, repository, "build the typed query for the next task", "user"),
            "check": unit(kernel, store, repository, "run the resume check on a copy of the store", "user"),
            "order": unit(kernel, store, repository, "research first, then build, then the resume check", "user"),
            "order question": unit(
                kernel,
                store,
                repository,
                "Research first, then build, then the resume check. Is that the order?",
                "model",
            ),
            "done report": unit(kernel, store, repository, "The research task is done. Close it?", "model"),
            "place": unit(kernel, store, repository, "work in the notes repository on branch feat/next-task", "user"),
            "rule": unit(kernel, store, repository, "always write the tests first", "user"),
            "unrelated": unit(kernel, store, repository, "thanks", "user"),
        }
        units["goal act"] = unit(kernel, store, repository, "yes to the goal", "user", units["goal proposal"])
        units["order act"] = unit(kernel, store, repository, "yes, in that order", "user", units["order question"])
        units["done act"] = unit(kernel, store, repository, "yes, close it", "user", units["done report"])
        things = {name: new_iri() for name in ("goal", "research", "build", "check", "repository", "branch", "rule")}
        made = {
            name: new_iri()
            for name in (
                "goal v1",
                "goal v2",
                "research",
                "build",
                "check",
                "research-build v1",
                "research-build v2",
                "build-check v1",
                "build-check v2",
                "done v1",
                "done v2",
                "at repository",
                "at branch",
                "rule",
            )
        }
        accepted(
            kernel,
            store,
            "goal read from the model",
            typing(things["goal"], [OBO.IAO_0000005]),
            by_user(made["goal v1"], units["goal proposal"], DEV.hasGoal, things["goal"]),
        )
        accepted(
            kernel,
            store,
            "goal confirmed by the user",
            by_user(made["goal v2"], units["goal act"], DEV.hasGoal, things["goal"], previous=made["goal v1"]),
        )
        for name in ("research", "build", "check"):
            accepted(
                kernel,
                store,
                f"task {name}",
                typing(things[name], [OBO.IAO_0000005]),
                by_user(made[name], units[name], DEV.hasTask, things[name]),
            )
        for earlier, later in (("research", "build"), ("build", "check")):
            accepted(
                kernel,
                store,
                f"{earlier} before {later}, read by the model",
                typing(things[earlier], [OBO.IAO_0000005]),
                typing(things[later], [OBO.IAO_0000005]),
                situation(
                    made[f"{earlier}-{later} v1"],
                    [units["order question"]],
                    GIST.precedesDirectly,
                    things[earlier],
                    URIRef(things[later]),
                ),
            )
            accepted(
                kernel,
                store,
                f"{earlier} before {later}, confirmed by the user",
                situation(
                    made[f"{earlier}-{later} v2"],
                    [units["order act"]],
                    GIST.precedesDirectly,
                    things[earlier],
                    URIRef(things[later]),
                    previous=made[f"{earlier}-{later} v1"],
                ),
            )
        accepted(
            kernel,
            store,
            "completion reported by the model",
            by_user(made["done v1"], units["done report"], DEV.completesTask, things["research"]),
        )
        accepted(
            kernel,
            store,
            "completion confirmed by the user",
            by_user(
                made["done v2"], units["done act"], DEV.completesTask, things["research"], previous=made["done v1"]
            ),
        )
        accepted(
            kernel,
            store,
            "where the work is",
            typing(things["repository"], [OBO.APOLLO_SV_00000522, PROV.Location]),
            typing(things["branch"], [FORGE.Branch, PROV.Location]),
            by_user(made["at repository"], units["place"], PROV.atLocation, things["repository"]),
            by_user(made["at branch"], units["place"], PROV.atLocation, things["branch"]),
        )
        accepted(
            kernel,
            store,
            "rule",
            typing(things["rule"], [OBO.IAO_0000055]),
            by_user(made["rule"], units["rule"], DEV.hasRule, things["rule"]),
        )
    return [
        question(
            "validated-goals",
            GOALS_QUERY,
            {units["goal act"]: "yes to the goal"},
            [units["goal proposal"], units["unrelated"]],
            [made["goal v2"]],
            [],
        ),
        question(
            "current-task",
            CURRENT_TASKS_QUERY,
            {units["build"]: "build the typed query", units["check"]: "run the resume check"},
            [units["research"], units["done report"]],
            [made["build"], made["check"]],
            [],
        ),
        question(
            "completed-tasks",
            COMPLETED_TASKS_QUERY,
            {units["done act"]: "close it"},
            [units["done report"]],
            [made["done v2"]],
            [],
        ),
        question(
            "location",
            LOCATION_QUERY,
            {units["place"]: "on branch feat/next-task"},
            [units["unrelated"]],
            [made["at repository"], made["at branch"]],
            [],
        ),
        question(
            "next-action",
            NEXT_TASKS_QUERY,
            {units["build"]: "build the typed query for the next task"},
            [units["research"], units["check"]],
            [made["build"]],
            [],
        ),
        question(
            "general-rules",
            RULES_QUERY,
            {units["rule"]: "always write the tests first"},
            [units["unrelated"]],
            [made["rule"]],
            [UNWRITTEN_RULE],
        ),
    ]


@pytest.fixture(scope="module")
def synthetic(kernel: Kernel, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[dict]]:
    root = tmp_path_factory.mktemp("synthetic")
    store = root / "store"
    return store, synthetic_questions(kernel, store, git_repository(root / "repo"))


def written(path: Path, questions: list[dict]) -> Path:
    path.write_text(json.dumps({"questions": questions}, indent=2), encoding="utf-8")
    return path


def run_gate(store: Path, expected_answers: Path, *argv: str) -> tuple[int, dict]:
    environment = {**os.environ, LIVE_STORE_COPY_ENV: str(store), EXPECTED_ANSWERS_ENV: str(expected_answers)}
    completed = subprocess.run(
        [*GATE, *argv], cwd=ENGINE_DIR, env=environment, capture_output=True, text=True, check=False
    )
    report = completed.stdout[completed.stdout.rindex("\n{\n") + 1 :]
    return completed.returncode, json.loads(report)


def test_should_pass_on_a_named_store_copy_and_report_the_measured_miss_as_an_expected_failure(
    synthetic: tuple[Path, list[dict]], tmp_path: Path
) -> None:
    store, questions = synthetic
    code, report = run_gate(store, written(tmp_path / "expected-answers.json", questions))
    assert (code, report["passed"], report["failures"]) == (0, True, []), report
    assert report["store"] == str(store)
    assert report["collected"] == 23
    assert report["outcomes"] == {"passed": 22, "xfailed": 1}
    assert [failure.rsplit("::", 1)[-1] for failure in report["expected_failures"]] == [
        f"{MEASURED_MISS_CHECK}[general-rules]"
    ]


def test_should_fail_when_the_store_copy_answers_other_assertions_than_the_expected_ones(
    synthetic: tuple[Path, list[dict]], tmp_path: Path
) -> None:
    store, questions = synthetic
    wrong = [
        {**asked, "expected_assertions": [new_iri()]} if asked["key"] == "next-action" else asked for asked in questions
    ]
    code, report = run_gate(store, written(tmp_path / "expected-answers.json", wrong), "-k", EXACT_ANSWER_CHECK)
    assert (code, report["passed"]) == (1, False), report
    assert report["outcomes"] == {"failed": 1, "passed": 5}
    assert report["failures"] == ["pytest exited 1"]
