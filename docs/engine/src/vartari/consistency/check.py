import re
import sys
from pathlib import Path

from pyshacl import validate
from rdflib import DC, PROV, RDF, RDFS, SKOS, Graph, Literal, Namespace, URIRef

FOLDER = Path(__file__).resolve().parent
OBO = Namespace("http://purl.obolibrary.org/obo/")
DEV = Namespace("https://w3id.org/vartari/development#")
ITEM = Namespace("urn:vartari:docs:text-fidelity:")
INTENT, SPEC = ITEM.intent, ITEM.spec
KINDS, TRANSFORMATIONS, DEFECTS, OUTCOMES, DECISIONS = (
    ITEM.kinds,
    ITEM.transformations,
    ITEM.defects,
    ITEM.outcomes,
    ITEM.decisions,
)
RECORD_FILE = re.compile(r"(\d{4}-\d{2}-\d{2})-[a-z0-9]+(-[a-z0-9]+)*\.md")
RECORD_SECTIONS = (
    "Context and problem",
    "Decision drivers",
    "Considered options",
    "Decision outcome",
    "Consequences",
)
FINDINGS_WITHOUT_TARGET = ("none", "outside")
SH = Namespace("http://www.w3.org/ns/shacl#")
TARGETS = (SH.targetClass, SH.targetObjectsOf, SH.targetSubjectsOf)


def section(text: str, heading: str) -> str:
    found = re.search(
        rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    if found is None:
        raise SystemExit(f"no section {heading!r}")
    return found.group(1)


def rows(text: str, heading: str) -> list[list[str]]:
    lines = [line.strip() for line in section(text, heading).splitlines()]
    table = [
        [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        for line in lines
        if line.startswith("|")
    ]
    for row in table[2:]:
        if len(row) != len(table[0]):
            raise SystemExit(f"a row of {heading!r} has {len(row)} cells: {row[0]!r}")
    return table[2:]


def node(group: str, name: str) -> URIRef:
    return ITEM[f"{group}:{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}"]


def concept(graph: Graph, scheme: URIRef, item: URIRef, label: str) -> None:
    graph.add((item, RDF.type, SKOS.Concept))
    graph.add((item, SKOS.inScheme, scheme))
    graph.add((item, RDFS.label, Literal(label)))


def intent_items(graph: Graph, intent: str) -> None:
    for heading in re.findall(
        r"^### (.+)$", section(intent, "Success criteria"), re.MULTILINE
    ):
        graph.add((INTENT, DEV.hasGoal, node("criterion", heading)))
        graph.add((node("criterion", heading), RDF.type, OBO.IAO_0000005))
    cases = re.findall(r"^- \*\*(.+?)\*\*", section(intent, "Problem"), re.MULTILINE)
    questions = re.findall(r"^- (.+)$", section(intent, "Open questions"), re.MULTILINE)
    lines = section(intent, "Open questions").splitlines()
    listed = [line for line in lines if line and not line.startswith("[")]
    if len(listed) != len(questions):
        raise SystemExit("an item of 'Open questions' is not a '- ' list item")
    for group, texts in (("case", cases), ("question", questions)):
        for text in texts:
            graph.add((node(group, text), RDF.type, PROV.Entity))
            graph.add((node(group, text), DC.source, INTENT))


def spec_items(graph: Graph, spec: str) -> list[str]:
    problems = []
    for kind, *cells in rows(spec, "Kinds of text"):
        concept(graph, KINDS, node("kind", kind), kind)
        problems += [f"kind {kind!r} has an empty cell" for cell in cells if not cell]
    for outcome in ("reported", "refused"):
        concept(graph, OUTCOMES, node("outcome", outcome), outcome)
    for name, kind, outcome, where in rows(spec, "Allowed transformations"):
        concept(graph, TRANSFORMATIONS, node("transformation", name), name)
        graph.add((node("transformation", name), SKOS.broader, node("kind", kind)))
        graph.add(
            (node("transformation", name), SKOS.related, node("outcome", outcome))
        )
        if outcome == "reported" and not where:
            problems.append(f"transformation {name!r} is reported nowhere")
    requirements = section(spec, "Requirements")
    parsed = re.findall(
        r"^### `(.+?)`.*?\n(.*?)(?=^### |\Z)", requirements, re.MULTILINE | re.DOTALL
    )
    if len(parsed) != len(re.findall(r"^### ", requirements, re.MULTILINE)):
        raise SystemExit("a heading of 'Requirements' has no name in backticks")
    for name, body in parsed:
        graph.add((node("requirement", name), RDF.type, OBO.IAO_0000055))
        for criterion in re.findall(r"^- Criterion: (.+)$", body, re.MULTILINE):
            graph.add(
                (
                    node("requirement", name),
                    PROV.wasDerivedFrom,
                    node("criterion", criterion),
                )
            )
    for name, kind, _, requirement in rows(spec, "Defects against the contract"):
        concept(graph, DEFECTS, node("defect", name), name)
        graph.add((node("defect", name), SKOS.broader, node("kind", kind)))
        graph.add(
            (
                node("defect", name),
                PROV.wasDerivedFrom,
                node("requirement", requirement),
            )
        )
    kinds = {kind for kind, *_ in rows(spec, "Kinds of text")}
    kind_of = {name: kind for name, kind, *_ in rows(spec, "Allowed transformations")}
    for label, _, kind, finding in rows(
        spec, "Places where text changes or can change"
    ):
        if kind not in kinds:
            problems.append(f"place {label!r} names the unlisted kind {kind!r}")
        graph.add((node("place", label), RDF.type, PROV.Entity))
        graph.add((node("place", label), DC.identifier, Literal(label)))
        for part in finding.split(", "):
            part = part.strip("`")
            if part in FINDINGS_WITHOUT_TARGET:
                target = ITEM[part]
            elif part.startswith("defect: "):
                target = node("defect", part.removeprefix("defect: "))
            else:
                target = node("transformation", part)
                if kind_of.get(part) != kind:
                    problems.append(f"place {label!r}: {part!r} is not of {kind!r}")
            graph.add((node("place", label), PROV.wasDerivedFrom, target))
    for part in FINDINGS_WITHOUT_TARGET:
        concept(graph, ITEM.findings, ITEM[part], part)
    for heading, group in (
        ("Answers to the open questions", "question"),
        ("Answers to the observed cases", "case"),
    ):
        for text in re.findall(r"^### (.+)$", section(spec, heading), re.MULTILINE):
            graph.add((node("answer", text), RDF.type, PROV.Entity))
            graph.add((node("answer", text), PROV.wasDerivedFrom, node(group, text)))
    for text in re.findall(
        r"^- (.+)$", section(spec, "Decisions to record"), re.MULTILINE
    ):
        concept(graph, DECISIONS, node("decision", text), text)
    return problems


def record_items(graph: Graph, folder: Path, spec: str) -> list[str]:
    problems = []
    listed = re.findall(r"^- (.+)$", section(spec, "Decisions to record"), re.MULTILINE)
    for path in sorted(folder.iterdir()):
        named = RECORD_FILE.fullmatch(path.name)
        if named is None:
            problems.append(f"{path.name!r} is not named YYYY-MM-DD-«name».md")
            continue
        text = path.read_text(encoding="utf-8")
        decisions = re.findall(
            r"^Decision of the specification: (.+)$", text, re.MULTILINE
        )
        if len(decisions) != 1:
            problems.append(f"record {path.name!r} does not name one decision")
            continue
        if decisions[0] not in listed and any(
            node("decision", decisions[0]) == node("decision", one) for one in listed
        ):
            problems.append(f"record {path.name!r} changes the text of its decision")
        headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
        if headings[: len(RECORD_SECTIONS)] != list(RECORD_SECTIONS):
            problems.append(f"record {path.name!r} lacks a section or orders them")
        record = node("record", path.stem)
        graph.add((record, RDF.type, PROV.Entity))
        graph.add((record, DC.date, Literal(named.group(1))))
        graph.add((record, PROV.wasDerivedFrom, node("decision", decisions[0])))
    return problems


def failed_shapes(graph: Graph, shapes: Graph) -> set[str]:
    failed = set()
    for shape in shapes.subjects(RDF.type, SH.NodeShape):
        alone = Graph()
        for triple in shapes:
            if triple[1] not in TARGETS or triple[0] == shape:
                alone.add(triple)
        conforms, _, _ = validate(graph, shacl_graph=alone, inference="none")
        if not conforms:
            failed.add(str(shape).rsplit(":", 1)[-1])
    return failed


def without(graph: Graph, pattern: tuple) -> Graph:
    changed = Graph()
    removed = set(graph.triples(pattern))
    for triple in graph:
        if triple not in removed:
            changed.add(triple)
    return changed


def with_added(graph: Graph, *triples: tuple) -> Graph:
    changed = without(graph, (ITEM.nothing, None, None))
    for triple in triples:
        changed.add(triple)
    return changed


def controls(graph: Graph) -> dict[str, Graph]:
    transformation = next(graph.subjects(SKOS.inScheme, TRANSFORMATIONS))
    defect = next(graph.subjects(SKOS.inScheme, DEFECTS))
    place = next(graph.subjects(DC.identifier, None))
    question = next(graph.subjects(DC.source, INTENT))
    checked = {
        "CriterionHasRequirement": with_added(
            graph,
            (INTENT, DEV.hasGoal, ITEM.extra),
            (ITEM.extra, RDF.type, OBO.IAO_0000005),
        ),
        "RequirementServesCriterion": with_added(
            graph, (ITEM.extra, RDF.type, OBO.IAO_0000055)
        ),
        "TransformationHasOneKind": without(
            graph, (transformation, SKOS.broader, None)
        ),
        "TransformationHasOneOutcome": with_added(
            graph,
            (transformation, SKOS.related, node("outcome", "reported")),
            (transformation, SKOS.related, node("outcome", "refused")),
        ),
        "PlaceIsDecided": without(graph, (place, PROV.wasDerivedFrom, None)),
        "DefectBreaksRequirement": without(graph, (defect, PROV.wasDerivedFrom, None)),
        "DefectHasOneKind": without(graph, (defect, SKOS.broader, None)),
        "IntentItemIsAnswered": without(graph, (None, PROV.wasDerivedFrom, question)),
    }
    record = next(graph.subjects(DC.date, None), None)
    if record is not None:
        recorded = next(graph.objects(record, PROV.wasDerivedFrom))
        checked["RecordIsOfNamedDecision"] = without(
            graph, (record, PROV.wasDerivedFrom, None)
        )
        checked["DecisionHasAtMostOneRecord"] = with_added(
            graph, (ITEM.extra, PROV.wasDerivedFrom, recorded)
        )
    return checked


def main() -> int:
    intent = (FOLDER.parent / "intent.md").read_text(encoding="utf-8")
    spec = (FOLDER.parent / "spec.md").read_text(encoding="utf-8")
    shapes = Graph().parse(FOLDER / "shapes.ttl")
    graph = Graph()
    intent_items(graph, intent)
    problems = spec_items(graph, spec)
    problems += record_items(graph, FOLDER.parent / "adr", spec)
    problems += [f"shape {name} fails" for name in sorted(failed_shapes(graph, shapes))]
    declared = {
        str(shape).rsplit(":", 1)[-1]
        for shape in shapes.subjects(RDF.type, SH.NodeShape)
    }
    checked = controls(graph)
    problems += [
        f"shape {name} has no negative control"
        for name in sorted(declared - set(checked))
    ]
    for name, changed in checked.items():
        failed = failed_shapes(changed, shapes)
        if failed != {name}:
            problems.append(f"negative control of {name} made {sorted(failed)} fail")
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print(
        f"statements: {len(graph)}; shapes: {len(declared)}; negative controls failed as expected: {len(checked)}; problems: {len(problems)}"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
