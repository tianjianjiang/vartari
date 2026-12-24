import itertools
import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.acceptance.support import FIXTURE, batch, new_iri, propose, task_status, typing
from tests.acceptance.test_affirmative_reply import annotation
from tests.acceptance.test_mechanical_ingestion import (
    END_TURN,
    PREFIXES,
    SESSION_ID,
    SourceRecord,
    assistant_message,
    typed_message,
)
from vartari import api
from vartari.adapters import claude_code
from vartari.ingest import write_source
from vartari.kernel.gate import Kernel
from vartari.store.chain import Verdict
from vartari.store.store import Store

READ_VIEW_BOUND_S = 6.0
TURNS = 120
ASSERTIONS = 8
ACCEPT_SUGGESTION_COUNTS = (4, 8, 16)
UNITS = PREFIXES + "SELECT ?unit WHERE { ?unit a om:DiscourseUnit . }"
TURN_SECONDS = 2


@dataclass(frozen=True)
class Turn:
    proposal: str
    reply: str


@dataclass
class Conversation:
    store: Store
    turns: list[Turn]
    annotated: int = 0


def proposal_text(index: int) -> str:
    return f"Proposal {index:03d}: shall the next step start?"


def reply_text(index: int) -> str:
    return f"Go ahead with step {index:03d}"


def timestamp(second: int) -> str:
    return f"2026-12-15T{second // 3600:02d}:{second // 60 % 60:02d}:{second % 60:02d}.000Z"


def source_records(turns: int) -> list[SourceRecord]:
    records = []
    for index in range(turns):
        records.append(
            SourceRecord(
                str(uuid.uuid4()),
                timestamp(TURN_SECONDS * index * 2),
                assistant_message(f"msg_{index:03d}", {"type": "text", "text": proposal_text(index)}, END_TURN),
            )
        )
        records.append(
            SourceRecord(str(uuid.uuid4()), timestamp(TURN_SECONDS * (index * 2 + 1)), typed_message(reply_text(index)))
        )
    return records


def transcript(directory: Path, turns: int) -> Path:
    records = source_records(turns)
    parents = [None, *(record.uuid for record in records[:-1])]
    lines = [
        json.dumps(
            {
                "parentUuid": parent,
                "isSidechain": False,
                "sessionId": SESSION_ID,
                "uuid": record.uuid,
                "timestamp": record.timestamp,
                **record.body,
            },
            ensure_ascii=False,
        )
        + "\n"
        for record, parent in zip(records, parents, strict=True)
    ]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{SESSION_ID}.jsonl"
    path.write_text("".join(lines), encoding="utf-8")
    return path


def unit_iris(kernel: Kernel, store: Store) -> dict[str, str]:
    return {str(row["text"]): str(row["unit"]) for row in api.query_answers(kernel, store, UNITS).rows}


def accepted(result: api.ProposeResult) -> None:
    assert result.verdict is Verdict.ACCEPTED, result.to_json()


def derive_assertions(kernel: Kernel, store: Store, turns: list[Turn]) -> None:
    for turn in turns[:ASSERTIONS]:
        task = new_iri()
        status = task_status(new_iri(), [turn.reply], task, FIXTURE.potentialStatus)
        accepted(propose(kernel, store, batch(typing(task, [FIXTURE.Task]), status)))


def annotate_up_to(kernel: Kernel, conversation: Conversation, count: int) -> None:
    for turn in conversation.turns[conversation.annotated : count]:
        accepted(
            api.propose_turtle(kernel, conversation.store, annotation(turn.reply, turn.proposal, "AcceptSuggestion"))
        )
    conversation.annotated = max(conversation.annotated, count)


def timed_rebuild(kernel: Kernel, store: Store) -> float:
    started = time.perf_counter()
    api.compile_read_view(kernel, store)
    return time.perf_counter() - started


def doubling_ratios(times: list[float]) -> list[float]:
    return [later / earlier for earlier, later in itertools.pairwise(times)]


@pytest.fixture(scope="module")
def conversation(tmp_path_factory: pytest.TempPathFactory, kernel: Kernel) -> Iterator[Conversation]:
    root = tmp_path_factory.mktemp("read-view-latency")
    repository = root / "repo"
    repository.mkdir()
    source = claude_code.read(transcript(root / "transcripts", TURNS))
    with api.open_store(root / "store", kernel) as store:
        write_source(store, source, repository)
        texts = unit_iris(kernel, store)
        turns = [Turn(texts[proposal_text(index)], texts[reply_text(index)]) for index in range(TURNS)]
        derive_assertions(kernel, store, turns)
        yield Conversation(store, turns)


def test_should_rebuild_the_read_view_within_the_bound_while_accept_suggestion_acts_double(
    kernel: Kernel, conversation: Conversation, record_property: pytest.RecordProperty
) -> None:
    times = []
    for count in ACCEPT_SUGGESTION_COUNTS:
        annotate_up_to(kernel, conversation, count)
        times.append(timed_rebuild(kernel, conversation.store))
    report = {
        "bound_s": READ_VIEW_BOUND_S,
        "turns": TURNS,
        "assertions": ASSERTIONS,
        "accept_suggestion_counts": list(ACCEPT_SUGGESTION_COUNTS),
        "rebuild_s": [round(elapsed, 3) for elapsed in times],
        "ratio_per_doubling": [round(ratio, 2) for ratio in doubling_ratios(times)],
    }
    record_property("read_view_latency", json.dumps(report))
    print(f"read view latency: {json.dumps(report)}")
    assert max(times) <= READ_VIEW_BOUND_S, report
