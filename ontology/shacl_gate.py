import argparse
import re
import sys
from pathlib import Path

import pyshacl
import rdflib
from rdflib import BNode, Graph, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import RDF, SH

HERE = Path(__file__).resolve().parent
TBOX = HERE / "memory.ttl"
DEVELOPMENT = HERE / "development.ttl"
TBOX_FILES = (TBOX, DEVELOPMENT)
SHAPES = HERE / "shapes.ttl"
RULES = HERE / "rules.ttl"
EXAMPLE = HERE / "fixtures/example.ttl"
INVALID = HERE / "fixtures/shacl-invalid.ttl"
EXPECTED = HERE / "expected-violations.tsv"
PROBE = Namespace("urn:validate-probe:")
OM = Namespace("https://w3id.org/vartari/ontology#")
EX = Namespace("https://w3id.org/vartari/example#")
TARGETS = {
    SH.targetClass,
    SH.targetNode,
    SH.targetObjectsOf,
    SH.targetSubjectsOf,
    SH.target,
}
LOGICAL = {
    SH.OrConstraintComponent: SH["or"],
    SH.XoneConstraintComponent: SH.xone,
    SH.AndConstraintComponent: SH["and"],
    SH.NotConstraintComponent: SH["not"],
}
BAD_NODE = re.compile(r"^ex:(bad_[A-Za-z0-9_]+)\s+a\s", re.MULTILINE)


def graph_of(paths):
    graph = rdflib.Graph()
    for path in paths:
        graph.parse(path, format="turtle")
    return graph


def local(node):
    return str(node).rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def owning_shape(shapes, node):
    seen = set()
    while isinstance(node, BNode) and node not in seen:
        seen.add(node)
        referrers = list(shapes.subjects(None, node))
        if not referrers:
            return "(anonymous)"
        node = referrers[0]
    return local(node)


def path_text(shapes, path):
    if path is None:
        return "-"
    if isinstance(path, URIRef):
        return shapes.namespace_manager.normalizeUri(path)
    inverse = shapes.value(path, SH.inversePath)
    if inverse is not None:
        return f"^{shapes.namespace_manager.normalizeUri(inverse)}"
    alternatives = shapes.value(path, SH.alternativePath)
    if alternatives is not None:
        return "|".join(
            path_text(shapes, member) for member in Collection(shapes, alternatives)
        )
    return "(complex path)"


def render(shapes, node):
    if isinstance(node, URIRef):
        return shapes.namespace_manager.normalizeUri(node)
    if not isinstance(node, BNode):
        return str(node)
    if shapes.value(node, RDF.first) is not None:
        return (
            "("
            + " , ".join(render(shapes, member) for member in Collection(shapes, node))
            + ")"
        )
    parts = sorted(
        f"{local(p)}={render(shapes, o)}"
        for p, o in shapes.predicate_objects(node)
        if p != RDF.type
    )
    return "[" + " ".join(parts) + "]"


class Prober:
    def __init__(self, shapes, data):
        self.shapes = shapes
        self.data = data
        self.untargeted = Graph()
        for triple in shapes:
            if triple[1] not in TARGETS:
                self.untargeted.add(triple)

    def conforms(self, focus, predicate, value, extra=None):
        probes = Graph()
        probes += self.untargeted
        if extra is not None:
            probes += extra
        probes.add((PROBE.shape, RDF.type, SH.NodeShape))
        probes.add((PROBE.shape, SH.targetNode, focus))
        probes.add((PROBE.shape, predicate, value))
        return pyshacl.validate(
            self.data, shacl_graph=probes, inference="none", advanced=True
        )[0]

    def member_conforms(self, focus, member):
        extra = Graph()
        head = BNode()
        Collection(extra, head, [member])
        return self.conforms(focus, SH["and"], head, extra)

    def explain_member(self, focus, member):
        inner = self.shapes.value(member, SH["and"])
        if inner is None:
            return render(self.shapes, member)
        failing = [
            m
            for m in Collection(self.shapes, inner)
            if not self.member_conforms(focus, m)
        ]
        return "and(" + " , ".join(self.explain_member(focus, m) for m in failing) + ")"

    def explain(self, focus, shape, predicate):
        explanations = []
        for value in self.shapes.objects(shape, predicate):
            if self.conforms(focus, predicate, value):
                continue
            if predicate == SH["not"]:
                explanations.append(f"not {render(self.shapes, value)}")
                continue
            members = list(Collection(self.shapes, value))
            if predicate == SH["and"]:
                parts = [
                    self.explain_member(focus, m)
                    for m in members
                    if not self.member_conforms(focus, m)
                ]
            elif predicate == SH.xone:
                parts = [
                    "conforms"
                    if self.member_conforms(focus, m)
                    else self.explain_member(focus, m)
                    for m in members
                ]
            else:
                parts = [self.explain_member(focus, m) for m in members]
            explanations.append(f"{local(predicate)}(" + " | ".join(parts) + ")")
        return " ; ".join(explanations) or "(no single failing constraint found)"


def signatures(report, shapes, data):
    raw = []
    prober = Prober(shapes, data)
    for result in report.objects(None, SH.result):
        focus = report.value(result, SH.focusNode)
        component_iri = report.value(result, SH.sourceConstraintComponent)
        source = report.value(result, SH.sourceShape)
        path = report.value(result, SH.resultPath)
        message = " | ".join(
            sorted(str(m) for m in report.objects(result, SH.resultMessage))
        )
        details = sorted(
            f"{path_text(shapes, report.value(d, SH.resultPath))} {local(report.value(d, SH.sourceConstraintComponent)).removesuffix('ConstraintComponent')}"
            for d in report.objects(result, SH.detail)
        )
        if details:
            message = "detail: " + " ; ".join(details)
        raw.append((focus, component_iri, source, path, message))
    results = {}
    for focus, component_iri, source, path, message in raw:
        component = local(component_iri).removesuffix("ConstraintComponent")
        if component_iri in LOGICAL and path is None:
            message = prober.explain(focus, source, LOGICAL[component_iri])
        signature = (
            owning_shape(shapes, source),
            f"{path_text(shapes, path)} {component} {message}",
        )
        results.setdefault(focus, []).append(signature)
    return results


def validate(paths):
    shapes = graph_of([SHAPES])
    data = graph_of([*TBOX_FILES, *paths])
    conforms, report, _ = pyshacl.validate(
        data, shacl_graph=shapes, inference="none", advanced=True
    )
    return conforms, signatures(report, shapes, data)


def declared_bad_nodes():
    return sorted(set(BAD_NODE.findall(INVALID.read_text(encoding="utf-8"))))


def expected_map():
    expected = {}
    for number, line in enumerate(
        EXPECTED.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        node, catalogue, shape, *fragments = line.split("\t")
        if node in expected or not fragments or not catalogue.strip():
            sys.exit(
                f"{EXPECTED.name}:{number}: duplicate node, no catalogue row or no fragment: {node}"
            )
        expected[node] = (shape, fragments)
    return expected


def example_subjects():
    return {s for s in graph_of([EXAMPLE]).subjects() if isinstance(s, URIRef)}


def must_conform(label, paths):
    conforms, results = validate(paths)
    print(f"SHACL {label}: conforms {conforms}, focus nodes flagged {len(results)}")
    for focus, signatures in sorted(results.items()):
        for shape, detail in signatures:
            print(f"  {local(focus)}: {shape} {detail}")
    return 0 if conforms else 1


def negative():
    conforms, results = validate([EXAMPLE, INVALID])
    by_local = {
        local(focus): signatures
        for focus, signatures in results.items()
        if isinstance(focus, URIRef)
    }
    bad = declared_bad_nodes()
    expected = expected_map()
    failures = [
        f"bad node without a map line: {node}" for node in bad if node not in expected
    ]
    failures += [
        f"map line for an undeclared node: {node}"
        for node in expected
        if node not in bad
    ]
    matched = 0
    for node in (n for n in bad if n in expected):
        shape, fragments = expected[node]
        signatures = by_local.get(node, [])
        missing = [
            f
            for f in fragments
            if not any(s == shape and f in detail for s, detail in signatures)
        ]
        if not signatures:
            failures.append(f"not flagged: {node}")
        elif missing:
            failures.append(
                f"not flagged for the expected reason: {node} wanted {shape} {missing}, got {signatures}"
            )
        else:
            matched += 1
    flagged_examples = sorted(local(n) for n in example_subjects() if n in results)
    failures += [
        f"example node flagged: {node} {by_local[node]}" for node in flagged_examples
    ]
    helpers = sorted(n for n in by_local if n not in bad and n not in flagged_examples)
    print(
        f"SHACL TBox + example + shacl-invalid: conforms {conforms}; declared bad nodes {len(bad)}, map lines {len(expected)}, "
        f"flagged for the expected reason {matched}; example nodes flagged {len(flagged_examples)}"
    )
    if helpers:
        print(f"  informational: helper nodes of shacl-invalid also flagged: {helpers}")
    for failure in failures:
        print(f"  FAIL {failure}")
    return 1 if failures or conforms else 0


def derived_channels(paths):
    data = graph_of([*TBOX_FILES, *paths])
    stated = {
        node: set(data.objects(node, OM.channel))
        for node in data.subjects(RDF.type, OM.RelationshipSituation)
    }
    expanded = pyshacl.shacl_rules(data, shacl_graph=graph_of([RULES]), advanced=True)
    return {
        node: (channels, set(expanded.objects(node, OM.channel)))
        for node, channels in stated.items()
    }


def rules():
    example = derived_channels([EXAMPLE])
    agreeing = sorted(
        local(node)
        for node, (stated, derived) in example.items()
        if stated and derived == stated
    )
    control = derived_channels([EXAMPLE, INVALID])[EX.bad_assertion_channel_too_low]
    caught = control[1] != control[0]
    print(
        f"SHACL rules: example assertions {len(example)}, derived channel equals the stated one for {len(agreeing)} "
        f"{agreeing}; control bad_assertion_channel_too_low stated {sorted(map(local, control[0]))}, "
        f"derived {sorted(map(local, control[1]))}, caught {caught}"
    )
    return 0 if example and len(agreeing) == len(example) and caught else 1


def dump():
    _, results = validate([EXAMPLE, INVALID])
    by_local = {local(focus): signatures for focus, signatures in results.items()}
    for node in declared_bad_nodes():
        for shape, detail in by_local.get(node, [("(not flagged)", "")]):
            print(f"{node}\t{shape}\t{detail}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="SHACL gate without inference; the TBox is merged into the data graph (decisions 7, 54)."
    )
    parser.add_argument(
        "mode", choices=["tbox", "example", "negative", "rules", "dump"]
    )
    mode = parser.parse_args().mode
    if mode == "tbox":
        sys.exit(must_conform("TBox alone", []))
    if mode == "example":
        sys.exit(must_conform("TBox + example", [EXAMPLE]))
    if mode == "negative":
        sys.exit(negative())
    if mode == "rules":
        sys.exit(rules())
    dump()
