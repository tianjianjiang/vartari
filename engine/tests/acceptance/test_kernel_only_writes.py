"""The kernel is the only path that changes the accepted view or a record's derived state."""

import ast
import importlib.metadata
import inspect
import json
import operator
import re
import shutil
import sqlite3
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import rdflib

import vartari.kernel.gate
from tests.acceptance.support import function_query
from tests.acceptance.test_accepted_view_integrity import annotation_turtle, planted_corruption
from tests.kernel.conftest import ConsistentDl
from vartari import api, checkpoint, engine_version, journal, read
from vartari.checkpoint import VALIDATION_RECORD
from vartari.engine_version import ENGINE_SOURCE, engine_sha256, engine_sha256_of
from vartari.kernel.gate import Kernel
from vartari.kernel.hermit_client import CACHE_DIR_ENV, HERMIT_JAR, SERVER_CLASS, classes_dir
from vartari.kernel.shacl_warm import GateResult
from vartari.store.chain import ErasureReason, EventKind, Verdict
from vartari.store.ledger import Ledger
from vartari.store.sqlite_index import SqliteIndex
from vartari.store.states import RecordState
from vartari.store.store import Store, local_now

SESSION = "kernel-only-writes"
USER = api.STORE_USER_IRI
BYPASS_NAMES = frozenset({"write", "record_draft", "retract", "erase", "ledger", "index", "append"})
LEDGER_WRITERS = frozenset({"record", "record_erasure"})
FORGED_SUBJECT = "https://example.org/forged"
FORGED_DESCRIPTION = (
    f"<{FORGED_SUBJECT}> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
    "<https://w3id.org/vartari/ontology#DiscourseAnnotation> .\n"
).encode()
JAVA_SOURCE = "kernel/java/HermitServer.java"
NEVER_RECORDED_UNIT = "urn:uuid:00000000-0000-4000-8000-000000000000"
ENGINE_DISTRIBUTIONS = ("rdflib", "pyshacl", "owlrl", "pyparsing")


def public_names(subject: object) -> set[str]:
    return {name for name in dir(subject) if not name.startswith("_")}


def user_unit(kernel: Kernel, store: Store, words: str, repository: Path, responds_to: str | None = None) -> str:
    result = api.propose_text(kernel, store, words, "user", repository, SESSION, responds_to=responds_to)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return result.records[0]


def model_unit(kernel: Kernel, store: Store, words: str, repository: Path) -> str:
    result = api.propose_text(kernel, store, words, "model", repository, SESSION)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return result.records[0]


def confirmation(kernel: Kernel, store: Store, repository: Path, question: str) -> str:
    proposal = model_unit(kernel, store, question, repository)
    return user_unit(kernel, store, "yes", repository, responds_to=proposal)


def annotation(kernel: Kernel, store: Store, unit: str) -> str:
    record = f"urn:uuid:{uuid.uuid4()}"
    turtle = f"""
@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
<{record}> a om:DiscourseAnnotation ;
    om:annotates <{unit}> ;
    om:dialogueAct [ a om:Inform ] ;
    om:dimension om:taskDimension ;
    om:channel om:modelChannel ;
    om:contentAddress "sha256:{"0" * 64}" ;
    om:ingestionTime "{local_now()}"^^xsd:dateTime ;
    prov:wasGeneratedBy [ a om:ModelCall ; om:modelName "fixture" ; om:promptVersion "fixture" ] .
"""
    result = api.propose_turtle(kernel, store, turtle)
    assert result.verdict is Verdict.ACCEPTED, result.to_json()
    return record


def subjects_of(graph: rdflib.Graph) -> set[str]:
    return {str(subject) for subject in graph.subjects()}


def test_should_expose_no_writer_that_bypasses_the_kernel(tmp_path: Path, kernel: Kernel) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        assert public_names(store) & BYPASS_NAMES == set()
    assert "record_check" not in vars(vartari.kernel.gate)
    assert "append" not in public_names(Ledger)
    assert "forget" not in public_names(SqliteIndex)


def test_should_expose_no_public_store_or_ledger_writer_after_a_unit_is_accepted() -> None:
    assert "append" not in public_names(Store)
    assert LEDGER_WRITERS & public_names(Ledger) == set()
    assert "delete_record_rows" not in public_names(SqliteIndex)


def test_should_keep_a_forged_unit_description_out_of_the_accepted_view(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        before = len(store.entries())
        with pytest.raises(AttributeError):
            operator.attrgetter("append")(store)(
                EventKind.UNIT_DESCRIPTION, f"urn:uuid:{uuid.uuid4()}", FORGED_DESCRIPTION, (unit,)
            )
        assert len(store.entries()) == before
        assert FORGED_SUBJECT not in subjects_of(api.accepted_view(store))


def test_should_let_a_forged_unit_description_reach_the_accepted_view_only_through_the_private_store_appender(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        store._append(EventKind.UNIT_DESCRIPTION, f"urn:uuid:{uuid.uuid4()}", FORGED_DESCRIPTION, (unit,))
        assert FORGED_SUBJECT in subjects_of(api.accepted_view(store))


def test_should_retract_an_accepted_record_through_the_kernel(tmp_path: Path, repository: Path, kernel: Kernel) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        reading = annotation(kernel, store, unit)
        assert reading in subjects_of(api.accepted_view(store))
        act = confirmation(kernel, store, repository, "Retract that reading?")
        kernel.retract(store, [reading], act, USER)
        assert store.state(reading).state is RecordState.RETRACTED
        assert reading not in subjects_of(api.accepted_view(store))
        assert api.validate(kernel, store).conforms is True


def test_should_erase_an_accepted_record_through_the_kernel(tmp_path: Path, repository: Path, kernel: Kernel) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        unit = user_unit(kernel, store, "my key is sk-test-0000", repository)
        reading = annotation(kernel, store, unit)
        assert reading in subjects_of(api.accepted_view(store))
        act = confirmation(kernel, store, repository, "Erase the unit that holds the key?")
        kernel.erase(store, [reading], ErasureReason.CONFIDENTIALITY, act, USER)
        assert store.state(reading).state is RecordState.ERASED
        assert reading not in subjects_of(api.accepted_view(store))
        assert api.validate(kernel, store).conforms is True


def test_should_not_expose_the_index_for_forged_entries(tmp_path: Path, kernel: Kernel) -> None:
    with api.open_store(tmp_path / "store", kernel) as store, pytest.raises(AttributeError):
        operator.attrgetter("index")(store)


def test_should_write_the_unit_description_with_only_its_unit_as_ref(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        units = [user_unit(kernel, store, words, repository) for words in ("the deadline is Friday", "lunch at noon")]
        refs = [entry.refs for entry in store.entries() if entry.kind is EventKind.UNIT_DESCRIPTION]
        assert refs == [(unit,) for unit in units]


def append_byte(path: Path) -> None:
    path.write_bytes(path.read_bytes() + b"\n")


@pytest.fixture
def engine_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setenv(CACHE_DIR_ENV, str(tmp_path / "cache"))
    source = tmp_path / "vartari"
    shutil.copytree(ENGINE_SOURCE, source, ignore=shutil.ignore_patterns("__pycache__"))
    jar = tmp_path / "HermiT.jar"
    shutil.copyfile(HERMIT_JAR, jar)
    return source, jar


EngineChange = Callable[[Path, Path, pytest.MonkeyPatch], None]


def changed_python_source(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_byte(source / "read.py")


def changed_java_source(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_byte(source / JAVA_SOURCE)


def changed_jar(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_byte(jar)


def changed_distribution(distribution: str) -> EngineChange:
    installed = importlib.metadata.version

    def change(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            importlib.metadata,
            "version",
            lambda name: f"{installed(name)}+changed" if name == distribution else installed(name),
        )

    return change


def changed_python_version(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "version", f"{sys.version} changed")


def changed_sqlite_version(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sqlite3, "sqlite_version", f"{sqlite3.sqlite_version}.1")


def changed_java_executable(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = source.parent / "other-java"
    other.write_bytes(b"")
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: str(other))


def changed_server_classes(source: Path, jar: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    compiled = classes_dir()
    compiled.mkdir(parents=True)
    (compiled / f"{SERVER_CLASS}.class").write_bytes(b"\xca\xfe\xba\xbe")


ENGINE_CHANGES: dict[str, EngineChange] = {
    "python-source": changed_python_source,
    "java-source": changed_java_source,
    "hermit-jar": changed_jar,
    **{name: changed_distribution(name) for name in ENGINE_DISTRIBUTIONS},
    "python-version": changed_python_version,
    "sqlite-version": changed_sqlite_version,
    "java-executable": changed_java_executable,
    "server-classes": changed_server_classes,
}


@pytest.mark.parametrize("change", ENGINE_CHANGES.values(), ids=ENGINE_CHANGES.keys())
def test_should_change_the_engine_hash_when_one_engine_input_changes(
    engine_inputs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, change: EngineChange
) -> None:
    source, jar = engine_inputs
    before = engine_sha256_of(source, jar)
    assert engine_sha256_of(source, jar) == before
    change(source, jar, monkeypatch)
    assert engine_sha256_of(source, jar) != before


def test_should_compute_the_engine_hash_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    computed = []
    monkeypatch.setattr(engine_version, "engine_sha256_of", lambda *inputs: computed.append(inputs) or "0" * 64)
    engine_sha256.cache_clear()
    try:
        assert engine_sha256() == engine_sha256()
        assert len(computed) == 1
    finally:
        engine_sha256.cache_clear()


def test_should_not_serve_a_read_cached_by_another_engine(
    tmp_path: Path, repository: Path, kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    sparql = function_query("Inform")
    with api.open_store(tmp_path / "store", kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        reading = annotation(kernel, store, unit)
        assert [row["annotation"] for row in api.query_answers(kernel, store, sparql).rows] == [reading]
        for name in (read.READ_CACHE, read.READ_CACHE_STATED):
            (store.root / name).write_bytes(b"")
        assert api.query_answers(kernel, store, sparql).rows == []
        changed_distribution("owlrl")(tmp_path, tmp_path, monkeypatch)
        engine_sha256.cache_clear()
        try:
            assert [row["annotation"] for row in api.query_answers(kernel, store, sparql).rows] == [reading]
        finally:
            engine_sha256.cache_clear()


INFORMED_UNITS = function_query("Inform").replace(
    "SELECT ?annotation WHERE {", "SELECT ?unit WHERE { ?annotation om:annotates ?unit ."
)


def store_with_a_retracted_reading(root: Path, repository: Path, kernel: Kernel) -> str:
    with api.open_store(root, kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        reading = annotation(kernel, store, unit)
        act = confirmation(kernel, store, repository, "Retract that reading?")
        kernel.retract(store, [reading], act, USER)
        return reading


def reopened_answers(root: Path, kernel: Kernel) -> list[object]:
    with api.open_store(root, kernel) as store:
        return [row["unit"] for row in api.query_answers(kernel, store, INFORMED_UNITS).rows]


def test_should_not_cache_a_view_read_inside_a_tentative_closure(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    control = tmp_path / "control"
    attacked = tmp_path / "attacked"
    store_with_a_retracted_reading(control, repository, kernel)
    reading = store_with_a_retracted_reading(attacked, repository, kernel)
    with api.open_store(attacked, kernel) as store, store._tentative_closure([reading]):
        api.query_answers(kernel, store, INFORMED_UNITS)
    assert reopened_answers(attacked, kernel) == reopened_answers(control, kernel) == []


def recorded_validation(root: Path) -> dict[str, object]:
    return json.loads((root / VALIDATION_RECORD).read_text(encoding="utf-8"))


def test_should_validate_in_full_when_the_recorded_tip_is_not_on_the_chain(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        user_unit(kernel, store, "the deadline is Friday", repository)
        assert checkpoint.validated(kernel, store, root).mode == checkpoint.FULL
        assert checkpoint.validated(kernel, store, root).mode == checkpoint.INCREMENTAL
        record = recorded_validation(root)
        for forged in ({**record, "hash": "0" * 64}, {**record, "seq": int(record["seq"]) + 1}):
            journal.atomic_json(root / VALIDATION_RECORD, forged)
            assert checkpoint.validated(kernel, store, root).mode == checkpoint.FULL


def forged_tbox(kernel: Kernel, unit: str) -> rdflib.Graph:
    forged = rdflib.Graph()
    forged += kernel.tbox
    forged.parse(
        data=f"""@prefix om: <https://w3id.org/vartari/ontology#> .
<urn:forged:a> om:annotates <{unit}> ; om:dialogueAct [ a om:Inform ] .""",
        format="turtle",
    )
    return forged


def informed_units(kernel: Kernel, store: Store) -> list[str]:
    return sorted(str(row["unit"]) for row in api.query_answers(kernel, store, INFORMED_UNITS).rows)


CACHE_WRITERS: dict[str, Callable[[Store, Kernel, rdflib.Graph, str], object]] = {
    "compiled_view": lambda store, kernel, tbox, key: operator.attrgetter("compiled_view")(read)(
        store, tbox, kernel.rules, key
    ),
    "typed_answers": lambda store, kernel, tbox, key: operator.attrgetter("typed_answers")(read)(
        store, INFORMED_UNITS, tbox, kernel.rules, key
    ),
}


@pytest.mark.parametrize("writer", CACHE_WRITERS.values(), ids=CACHE_WRITERS.keys())
def test_should_not_let_a_public_read_function_cache_a_view_of_another_tbox(
    tmp_path: Path, repository: Path, kernel: Kernel, writer: Callable[[Store, Kernel, rdflib.Graph, str], object]
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        annotation(kernel, store, user_unit(kernel, store, "the deadline is Friday", repository))
        other = user_unit(kernel, store, "lunch at noon", repository)
        control = informed_units(kernel, store)
        for name in (read.READ_CACHE_KEY, read.READ_CACHE, read.READ_CACHE_STATED):
            (root / name).unlink(missing_ok=True)
        with pytest.raises(AttributeError):
            key = operator.attrgetter("view_key")(read)(store, kernel.ontology_sha256)
            writer(store, kernel, forged_tbox(kernel, other), key)
    with api.open_store(root, kernel) as store:
        assert informed_units(kernel, store) == control


def test_should_not_let_a_public_function_record_a_validation_that_never_ran(
    tmp_path: Path, repository: Path, kernel: Kernel
) -> None:
    root = tmp_path / "store"
    with api.open_store(root, kernel) as store:
        user_unit(kernel, store, "the deadline is Friday", repository)
        with pytest.raises(AttributeError):
            operator.attrgetter("record_validation")(checkpoint)(
                root, kernel.ontology_sha256, store, api.ValidationResult(True, [], 0)
            )
        assert checkpoint.validated(kernel, store, root).mode == checkpoint.FULL


@pytest.fixture(scope="module")
def disposable_kernel(fixture_ontology: Path) -> Iterator[Kernel]:
    opened = Kernel.open(fixture_ontology, dl=ConsistentDl())
    yield opened
    opened.close()


class ConformingGate:
    def check(self, *args: object, **kwargs: object) -> GateResult:
        return GateResult(True, rdflib.Graph(), 0)


def test_should_keep_checking_with_the_opened_configuration_after_its_public_names_are_reassigned(
    tmp_path: Path, repository: Path, fixture_ontology: Path
) -> None:
    root = tmp_path / "store"
    with Kernel.open(fixture_ontology, dl=ConsistentDl()) as kernel, api.open_store(root, kernel) as store:
        unit = user_unit(kernel, store, "the deadline is Friday", repository)
        kernel.gate = ConformingGate()
        kernel.dl = ConsistentDl()
        with pytest.raises(AttributeError):
            kernel.shapes = rdflib.Graph()
        record = f"urn:uuid:{uuid.uuid4()}"
        unchecked = annotation_turtle(unit, record).replace("om:dimension om:taskDimension ;\n", "")
        assert api.propose_turtle(kernel, store, unchecked).verdict is Verdict.REJECTED
        corrupt = f"urn:uuid:{uuid.uuid4()}"
        planted_corruption(store, annotation_turtle(NEVER_RECORDED_UNIT, corrupt), corrupt)
        assert checkpoint.validate_and_record(kernel, store, root).conforms is False


SOURCE_ROOT = Path(vartari.kernel.gate.__file__).resolve().parents[1]
TRUSTED_PACKAGE = "store."
TRUSTED_MODULES = frozenset({"kernel.gate"})
SQLITE_MODULE = "sqlite3"
PRIVATE_NAME = re.compile(r"^_[^_]")
NAME_LOOKUPS = frozenset({"getattr", "setattr", "attrgetter"})
STORE_SURFACE = frozenset(
    {
        "accepted_triples",
        "batch",
        "catch_up",
        "chain_entries",
        "clock",
        "close",
        "content",
        "entries",
        "files",
        "hash_at",
        "integrity_problem",
        "lexical",
        "lock",
        "match",
        "match_applied",
        "neighbourhood",
        "open",
        "origins",
        "rebuild_index",
        "record_entry",
        "require_intact",
        "require_no_batch",
        "root",
        "settle",
        "state",
        "states",
        "tip",
        "user_iri",
        "verify",
        "view_is_committed",
    }
)
LEDGER_SURFACE = frozenset(
    {
        "anchor_trails_by_one_batch",
        "anchor_trails_by_one_commit",
        "checkpoint",
        "close",
        "content",
        "entries",
        "entries_after",
        "files",
        "has_record",
        "hash_at",
        "head",
        "last_seq",
        "links_from",
        "open",
        "origins",
        "previous_hash_at",
        "read_anchor",
        "read_intent",
        "record_entry",
        "scrub_owed",
        "tip",
        "verify_content",
        "verify_head",
        "verify_rows",
    }
)
INDEX_SURFACE = frozenset(
    {
        "accepted_triples",
        "applied_seq",
        "checkpoint",
        "close",
        "files",
        "lexical",
        "match",
        "neighbourhood",
        "one_hop",
        "open",
        "require_checkpoint",
    }
)
READ_SURFACE = frozenset(
    {
        "accepted_records",
        "annotation_row",
        "answer_kind",
        "answers",
        "assertion_row",
        "compile_read_view",
        "entailed",
        "fresh_view",
        "load_view",
        "pattern_names",
        "prepared",
        "query_answers",
        "query_answers_each",
        "single",
        "stated_function",
        "stated_graph",
        "stored",
        "stored_text",
        "unit_row",
    }
)
KERNEL_SURFACE = frozenset(
    {
        "batch_verdicts",
        "candidate_violations",
        "classify",
        "close",
        "closure_view",
        "deadline",
        "erase",
        "extract",
        "facts",
        "fill_in",
        "finish",
        "in_graph",
        "index_factory",
        "mint",
        "ontology_sha256",
        "open",
        "out_of_graph",
        "previous_version",
        "propose",
        "propose_batch",
        "reason",
        "retract",
        "rules",
        "shapes",
        "stored_graph",
        "tbox",
        "time_limit",
        "time_limit_s",
        "validate_shapes",
        "write_candidate",
    }
)
CHECKPOINT_SURFACE = frozenset(
    {
        "candidate_of",
        "checkpoint",
        "checkpoint_query",
        "compile_block",
        "compile_staged",
        "entry_records",
        "note_annotations",
        "note_text",
        "note_turtle",
        "on_chain",
        "outcome_reasons",
        "remint",
        "require_iri",
        "require_zoned_time",
        "resume",
        "settled",
        "text_blocks",
        "turtle_records",
        "unstage_entry",
        "validate_and_record",
        "validated",
        "validation_record",
        "verified",
        "write_checkpoint",
    }
)


def module_name(path: Path) -> str:
    return path.relative_to(SOURCE_ROOT).with_suffix("").as_posix().replace("/", ".")


def source_modules() -> dict[str, ast.Module]:
    return {
        module_name(path): ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
    }


def is_trusted(module: str) -> bool:
    return module in TRUSTED_MODULES or module.startswith(TRUSTED_PACKAGE)


def looked_up_name(call: ast.Call) -> str | None:
    function = call.func
    name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", None)
    if name not in NAME_LOOKUPS:
        return None
    for argument in call.args:
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            return argument.value
    return None


def private_names(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Attribute):
        yield node.attr
    if isinstance(node, ast.Call) and (looked_up := looked_up_name(node)) is not None:
        yield looked_up
    if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("vartari"):
        yield from (alias.name for alias in node.names)


def private_accesses(module: str, tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        for name in private_names(node):
            if PRIVATE_NAME.match(name):
                yield f"{module}:{node.lineno} {name}"


def test_should_touch_private_members_only_inside_the_store_and_the_kernel() -> None:
    found = [
        access
        for module, tree in source_modules().items()
        if not is_trusted(module)
        for access in private_accesses(module, tree)
    ]
    assert found == []


def sqlite_imports(module: str, tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(alias.name == SQLITE_MODULE for alias in node.names):
            yield f"{module}:{node.lineno}"


def test_should_import_sqlite_only_inside_the_store() -> None:
    found = [
        line
        for module, tree in source_modules().items()
        if not module.startswith(TRUSTED_PACKAGE)
        for line in sqlite_imports(module, tree)
    ]
    assert found == []


def module_functions(module: object) -> set[str]:
    return {
        name
        for name, value in vars(module).items()
        if not name.startswith("_") and inspect.isfunction(value) and value.__module__ == module.__name__
    }


def test_should_keep_the_public_surface_of_the_store_and_its_readers_to_the_reviewed_names(
    tmp_path: Path, kernel: Kernel, disposable_kernel: Kernel
) -> None:
    with api.open_store(tmp_path / "store", kernel) as store:
        assert public_names(store) == STORE_SURFACE
    assert public_names(disposable_kernel) == KERNEL_SURFACE
    assert public_names(Ledger) == LEDGER_SURFACE
    assert public_names(SqliteIndex) == INDEX_SURFACE
    assert module_functions(read) == READ_SURFACE
    assert module_functions(checkpoint) == CHECKPOINT_SURFACE
