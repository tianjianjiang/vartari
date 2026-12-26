import argparse
import json
import os
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from vartari import __version__
from vartari.adapters import SourceError, transcript
from vartari.api import (
    CHANNELS,
    DEFAULT_LIMIT,
    StoreNotNamedError,
    audit,
    open_store,
    propose_text,
    propose_turtle,
    query_answers,
    repository_root,
    resolve_store,
    search,
    verify_json,
)
from vartari.checkpoint import (
    DEFAULT_COMPILE_LIMIT_S,
    NoteError,
    checkpoint,
    note_annotations,
    note_text,
    note_turtle,
    resume,
    unstage_entry,
    validate_and_record,
)
from vartari.export import export_store
from vartari.ingest import write_source
from vartari.kernel.batch import BatchShapeError, UnrelatedCandidateError
from vartari.kernel.gate import Kernel, KernelError
from vartari.kernel.tbox import tbox_facts
from vartari.ontology import OntologyParseError, tbox_graph
from vartari.orca_repair import repair_in_scope
from vartari.read import QueryShapeError
from vartari.reingest import reingest
from vartari.scalar_text import scalar_value_text
from vartari.store.chain import Verdict
from vartari.store.store import StoreError, local_now

STDIN_SOURCE = "-"
KEEP_LINE_BREAKS = ""
EXIT_OK = 0
EXIT_NOT_ACCEPTED = 1
EXIT_REFUSED = 2
EXIT_BRAKE = 3
REFUSED_ERRORS = (
    NoteError,
    SourceError,
    BatchShapeError,
    UnrelatedCandidateError,
    KernelError,
    QueryShapeError,
    StoreError,
    StoreNotNamedError,
    OSError,
    UnicodeDecodeError,
)

KernelOpener = Callable[[], AbstractContextManager[Kernel]]


class UsageError(ValueError):
    pass


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {number}")
    return number


def store_options() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--store",
        default=argparse.SUPPRESS,
        help="store directory (else $VARTARI_STORE; with neither, the command is refused)",
    )
    return parent


def build_parser() -> argparse.ArgumentParser:
    parent = store_options()
    parser = argparse.ArgumentParser(prog="vartari", description="vartari memory engine.", parents=[parent])
    parser.add_argument("--version", action="version", version=f"vartari {__version__}")
    commands = parser.add_subparsers(dest="command")
    propose = commands.add_parser(
        "propose_records", parents=[parent], help="propose Turtle records as one batch, or one text unit"
    )
    propose.add_argument("source", nargs="?", help="Turtle file, or - for standard input (the default)")
    propose.add_argument("--text", help="plain text to record as one layer-1 unit instead of Turtle")
    propose.add_argument("--channel", choices=sorted(CHANNELS), help="channel of the --text unit")
    propose.add_argument("--session", help="session id of the --text unit (default: a local timestamp)")
    propose.add_argument(
        "--responds-to", metavar="UNIT", help="write the --text unit as a confirmation act of this unit IRI"
    )
    find = commands.add_parser("search", parents=[parent], help="lexical search over accepted records")
    find.add_argument("query")
    find.add_argument("--repo", type=Path, help="keep only records written from this repository")
    find.add_argument("--limit", type=positive_int, default=DEFAULT_LIMIT)
    typed = commands.add_parser(
        "query",
        parents=[parent],
        help="typed SPARQL query over accepted records; it selects ?assertion, ?annotation or ?unit",
    )
    typed.add_argument("sparql")
    inspect = commands.add_parser("audit", parents=[parent], help="chain entries and derived states")
    inspect.add_argument("iri", nargs="?")
    exported = commands.add_parser(
        "export",
        parents=[parent],
        help="write the accepted records and every chain entry naming them to a new JSON file",
        description=(
            "Write the accepted records and every chain entry naming them to a new JSON file. "
            "The file is not a backup: it holds accepted records and their chain entries only, "
            "not held, pending, rejected or retracted records and not the full chain, "
            "and it cannot restore a store. Back up the store directory with cp -R."
        ),
    )
    exported.add_argument("target", type=Path, help="file to create; an existing file is never overwritten")
    commands.add_parser("validate", parents=[parent], help="validate the whole accepted view against the shapes")
    note = commands.add_parser(
        "note", parents=[parent], help="stage one text unit or one Turtle block for the next checkpoint"
    )
    note.add_argument("source", nargs="?", help="Turtle file, or - for standard input (the default)")
    note.add_argument("--text", help="plain text to stage as one layer-1 unit instead of Turtle")
    note.add_argument("--channel", choices=sorted(CHANNELS), help="channel of the --text unit")
    note.add_argument("--session", help="session id of the --text unit (default: a local timestamp)")
    note.add_argument("--responds-to", metavar="UNIT", help="stage the --text unit as a confirmation act of this unit")
    note.add_argument(
        "--observed-at", metavar="TIME", help="observation time of the original turn (ISO 8601 with offset)"
    )
    note.add_argument("--annotates", metavar="UNIT", help="stage dialogue-act annotations of this unit")
    note.add_argument(
        "--act", action="append", metavar="CLASS", help="communicative-function class of one act, repeatable"
    )
    note.add_argument("--model", help="model name that read the unit, for the --annotates annotations")
    note.add_argument(
        "--unstage",
        metavar="ENTRY",
        help=(
            "move the staged entry with this IRI (as listed by resume under journal) from journal/ to discarded/ "
            "in the store, bytes unchanged and never overwriting; the next checkpoint skips it. "
            "To restore: mv -n «store»/discarded/«file» «store»/journal/"
        ),
    )
    compiled = commands.add_parser(
        "checkpoint",
        parents=[parent],
        help="compile every staged note through the gate, write the checkpoint body, then verify and validate",
    )
    compiled.add_argument("--label", required=True)
    compiled.add_argument("--body", help="file holding the checkpoint body, or - for standard input")
    compiled.add_argument("--session", help="session id of the checkpoint unit (default: a local timestamp)")
    compiled.add_argument("--time-limit", type=float, default=DEFAULT_COMPILE_LIMIT_S, help="seconds per block")
    compiled.add_argument(
        "--source",
        type=Path,
        help="Claude Code transcript or Pi session file whose units are ingested first, in their own transaction",
    )
    resumed = commands.add_parser(
        "resume", parents=[parent], help="the checkpoints under a label, newest first, and the staged notes"
    )
    resumed.add_argument("--label", required=True)
    resumed.add_argument("--limit", type=positive_int)
    reingested = commands.add_parser(
        "reingest",
        parents=[parent],
        help="propose each held unit's bytes as a new unit through the gate; bytes already accepted are skipped",
    )
    reingested.add_argument("--time-limit", type=float, default=DEFAULT_COMPILE_LIMIT_S, help="seconds per unit")
    repaired = commands.add_parser(
        "repair-orca-prompts",
        parents=[parent],
        help="ingest as user units the Orca chat prompts of a transcript that Orca's journal marks as typed",
    )
    repaired.add_argument("--source", type=Path, required=True, help="session transcript written by an Orca chat")
    repaired.add_argument(
        "--snapshot",
        type=Path,
        required=True,
        help="existing journal snapshot file, taken beforehand with python -m tools.orca_journal_snapshot",
    )
    replayed = commands.add_parser(
        "replay",
        parents=[parent],
        help="run a replay plan of ingest, stage and compile steps as a durable workflow that resumes after a crash",
    )
    replayed.add_argument("plan", type=Path, nargs="?", help="JSON plan file listing the steps")
    replayed.add_argument(
        "--status", action="store_true", help="list the replay workflows of the store and their steps' states"
    )
    return parser


def emit(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def read_source(source: str | None, newline: str | None = None) -> str:
    if source is None or source == STDIN_SOURCE:
        return sys.stdin.read()
    with Path(source).open(encoding="utf-8", newline=newline) as opened:
        return opened.read()


def replaced_json(record_iri: str, code_points: int) -> dict[str, object]:
    return {"replaced": [{"record": record_iri, "code_points": code_points}]} if code_points else {}


def require_text_options(args: argparse.Namespace) -> None:
    if args.text is None:
        if getattr(args, "observed_at", None) is not None:
            raise UsageError("--observed-at applies only with --text")
        if args.channel is not None or args.session is not None or args.responds_to is not None:
            raise UsageError("--channel, --session and --responds-to apply only with --text")
        return
    if args.channel is None:
        raise UsageError("--text needs --channel model, tool or user")
    if args.source is not None:
        raise UsageError("give either --text or a Turtle source, not both")


def run_propose(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    require_text_options(args)
    data = None if args.text is not None else read_source(args.source)
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        if args.text is not None:
            root = repository_root(Path.cwd())
            session = args.session or local_now()
            text, count = scalar_value_text(args.text)
            result = propose_text(kernel, store, text, args.channel, root, session, args.responds_to)
            replaced = replaced_json(result.records[0], count)
        else:
            result = propose_turtle(kernel, store, data or "")
            replaced = {}
    emit({**result.to_json(), **replaced})
    return EXIT_OK if result.verdict is Verdict.ACCEPTED else EXIT_NOT_ACCEPTED


def run_search(args: argparse.Namespace, store_path: Path) -> int:
    with open_store(store_path) as store:
        hits = search(store, args.query, args.limit, args.repo)
    emit({"query": args.query, "hits": hits})
    return EXIT_OK


def run_query(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        answered = query_answers(kernel, store, args.sparql)
    emit({answered.key: answered.rows})
    return EXIT_OK


def run_audit(args: argparse.Namespace, store_path: Path) -> int:
    with open_store(store_path) as store:
        emit(audit(store, args.iri))
    return EXIT_OK


def run_export(args: argparse.Namespace, store_path: Path) -> int:
    verified, summary = export_store(store_path, args.target)
    if summary is None:
        emit({"error": "the chain does not verify; nothing was written", "verify": verify_json(verified)})
        return EXIT_BRAKE
    emit(summary)
    return EXIT_OK


def require_annotation_options(args: argparse.Namespace) -> bool:
    asked = args.annotates is not None or args.act is not None or args.model is not None
    if not asked:
        return False
    if args.text is not None or args.source is not None:
        raise UsageError("--annotates stages annotations; give no --text and no Turtle source with it")
    if args.annotates is None or not args.act or args.model is None:
        raise UsageError("--annotates needs --act and --model")
    return True


def run_unstage(args: argparse.Namespace, store_path: Path) -> int:
    given = (args.source, args.text, args.annotates, args.act, args.model, args.channel, args.session)
    if any(value is not None for value in given) or args.responds_to is not None or args.observed_at is not None:
        raise UsageError("--unstage takes only an entry IRI; give no source, --text, --annotates or other option")
    destination = unstage_entry(store_path, args.unstage)
    emit({"unstaged": args.unstage, "to": destination.relative_to(store_path).as_posix()})
    return EXIT_OK


def run_note(args: argparse.Namespace, store_path: Path) -> int:
    if args.unstage is not None:
        return run_unstage(args, store_path)
    if require_annotation_options(args):
        block, records = note_annotations(store_path, args.annotates, args.act, args.model, tbox_facts(tbox_graph()))
        emit({"staged": list(records), "block": block.iri, "observed_at": block.observed_at})
        return EXIT_OK
    require_text_options(args)
    if args.text is not None:
        root = repository_root(Path.cwd())
        text, count = scalar_value_text(args.text)
        staged = note_text(
            store_path, text, args.channel, root, args.session or local_now(), args.responds_to, args.observed_at
        )
        emit({"staged": [staged.iri], "observed_at": staged.observed_at, **replaced_json(staged.iri, count)})
        return EXIT_OK
    block, records = note_turtle(store_path, read_source(args.source), tbox_facts(tbox_graph()))
    emit({"staged": list(records), "block": block.iri, "observed_at": block.observed_at})
    return EXIT_OK


def run_checkpoint(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    body, count = (
        (None, 0) if args.body is None else scalar_value_text(read_source(args.body, newline=KEEP_LINE_BREAKS))
    )
    root = repository_root(Path.cwd())
    source = None if args.source is None else transcript.read(args.source)
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        ingested = None if source is None else write_source(store, source, root)
        sessions = None if source is None else list(dict.fromkeys(unit.container_id for unit in source.units))
        result = checkpoint(
            kernel, store, store_path, args.label, body, root, args.session or local_now(), args.time_limit, sessions
        )
    replaced = {} if result.written is None else replaced_json(result.written.records[0], count)
    emit({**result.to_json(), **replaced, "ingested": None if ingested is None else ingested.to_json()})
    if result.braked:
        return EXIT_BRAKE
    return EXIT_OK if result.compiled else EXIT_NOT_ACCEPTED


def run_resume(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        emit(resume(kernel, store, store_path, args.label, args.limit))
    return EXIT_OK


def run_reingest(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        result = reingest(kernel, store, store_path, args.time_limit)
    emit(result.to_json())
    if result.braked:
        return EXIT_BRAKE
    return EXIT_NOT_ACCEPTED if result.still_held else EXIT_OK


def run_repair(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    root = repository_root(Path.cwd())
    repaired = repair_in_scope(args.source, args.snapshot)
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        ingested = write_source(store, repaired.source, root)
        found = validate_and_record(kernel, store, store_path)
    emit(
        {
            **ingested.to_json(),
            "cases": repaired.cases,
            "snapshot": {"path": str(args.snapshot.absolute()), "sha256": repaired.snapshot_sha256},
            "transcript_sha256": ingested.container_hash,
            "validation": found.to_json(),
        }
    )
    return EXIT_OK if found.conforms else EXIT_NOT_ACCEPTED


def run_validate(store_path: Path, open_kernel: KernelOpener) -> int:
    with open_kernel() as kernel, open_store(store_path, kernel) as store:
        found = validate_and_record(kernel, store, store_path)
    emit(found.to_json())
    return EXIT_OK if found.conforms else EXIT_NOT_ACCEPTED


def run_replay(args: argparse.Namespace, store_path: Path, open_kernel: KernelOpener) -> int:
    from vartari import replay

    if args.status:
        if args.plan is not None:
            raise UsageError("--status lists every replay workflow; give no plan with it")
        emit(replay.status(store_path))
        return EXIT_OK
    if args.plan is None:
        raise UsageError("replay needs a plan file, or --status")
    try:
        result = replay.run(args.plan, store_path, repository_root(Path.cwd()), open_kernel)
    except replay.ReplayError as error:
        emit({"error": str(error)})
        return EXIT_REFUSED
    emit(result)
    if result["status"] == replay.SUCCESS:
        return EXIT_OK
    error = result["error"] or {}
    return EXIT_BRAKE if error.get("type") == replay.BrakeStepError.__name__ else EXIT_NOT_ACCEPTED


def main(argv: list[str] | None = None, open_kernel: KernelOpener = Kernel.open) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_OK
    try:
        store_path = resolve_store(getattr(args, "store", None), os.environ)
        if args.command == "propose_records":
            return run_propose(args, store_path, open_kernel)
        if args.command == "search":
            return run_search(args, store_path)
        if args.command == "query":
            return run_query(args, store_path, open_kernel)
        if args.command == "export":
            return run_export(args, store_path)
        if args.command == "validate":
            return run_validate(store_path, open_kernel)
        if args.command == "note":
            return run_note(args, store_path)
        if args.command == "checkpoint":
            return run_checkpoint(args, store_path, open_kernel)
        if args.command == "resume":
            return run_resume(args, store_path, open_kernel)
        if args.command == "reingest":
            return run_reingest(args, store_path, open_kernel)
        if args.command == "repair-orca-prompts":
            return run_repair(args, store_path, open_kernel)
        if args.command == "replay":
            return run_replay(args, store_path, open_kernel)
        return run_audit(args, store_path)
    except OntologyParseError as error:
        emit(error.to_json())
        return EXIT_BRAKE
    except (UsageError, *REFUSED_ERRORS) as error:
        emit({"error": str(error)})
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
