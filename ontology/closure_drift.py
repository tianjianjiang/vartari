import sys
from pathlib import Path

import rdflib
from rdflib import URIRef
from rdflib.collection import Collection
from rdflib.namespace import RDF, RDFS, SH

HERE = Path(__file__).resolve().parent
OM = rdflib.Namespace("https://w3id.org/vartari/ontology#")
LOGICAL = (SH["or"], SH["and"], SH.xone)
PROBE = URIRef("https://w3id.org/vartari/closure-probe#instance")


def short(graph, node):
    return graph.namespace_manager.normalizeUri(node)


def forward_path(shapes, property_shape):
    path = shapes.value(property_shape, SH.path)
    return path if isinstance(path, URIRef) else None


def constrains_more_than_path(shapes, property_shape):
    return any(p != SH.path for p in shapes.predicates(property_shape))


def nested_paths(shapes, node):
    found = set()
    members = []
    for predicate in LOGICAL:
        for head in shapes.objects(node, predicate):
            members += list(Collection(shapes, head))
    members += list(shapes.objects(node, SH["not"]))
    for member in members:
        if shapes.value(member, SH.path) is not None:
            found |= {p for p in [forward_path(shapes, member)] if p is not None}
        else:
            found |= declared_paths(shapes, member)
    return found


def declared_paths(shapes, node):
    found = {
        p
        for p in (forward_path(shapes, ps) for ps in shapes.objects(node, SH.property))
        if p is not None
    }
    return found | nested_paths(shapes, node)


def superclasses(tbox, cls):
    return set(tbox.transitive_objects(cls, RDFS.subClassOf))


def prefix_header(shapes):
    declarations = [
        (shapes.value(declaration, SH.prefix), shapes.value(declaration, SH.namespace))
        for declaration in shapes.objects(None, SH.declare)
    ]
    return "".join(
        f"PREFIX {prefix}: <{namespace}>\n" for prefix, namespace in declarations
    )


def sparql_selects(shapes, tbox, shape, classes):
    header = prefix_header(shapes)
    selects = [
        str(select)
        for target in shapes.objects(shape, SH.target)
        for select in shapes.objects(target, SH.select)
    ]
    for cls in classes:
        tbox.add((PROBE, RDF.type, cls))
        try:
            if any(
                row[0] == PROBE
                for select in selects
                for row in tbox.query(header + select)
            ):
                return True
        finally:
            tbox.remove((PROBE, RDF.type, cls))
    return False


def leaf_record_kinds(tbox):
    kinds = set(tbox.transitive_subjects(RDFS.subClassOf, OM.Record)) - {OM.Record}
    return {k for k in kinds if not any(tbox.subjects(RDFS.subClassOf, k))}


def main():
    tbox = rdflib.Graph().parse(HERE / "memory.ttl", format="turtle")
    shapes = rdflib.Graph().parse(HERE / "shapes.ttl", format="turtle")
    closed = sorted(s for s in shapes.subjects(SH.closed, rdflib.Literal(True)))
    failures = []
    closed_targets = {}
    for shape in closed:
        targets = set(shapes.objects(shape, SH.targetClass))
        for target in targets:
            closed_targets.setdefault(target, []).append(shape)
        allowed = {
            p
            for p in (
                forward_path(shapes, ps) for ps in shapes.objects(shape, SH.property)
            )
            if p is not None
        }
        declared = nested_paths(shapes, shape)
        declared |= {
            forward_path(shapes, ps)
            for ps in shapes.objects(shape, SH.property)
            if constrains_more_than_path(shapes, ps)
        }
        scope = (
            set().union(*(superclasses(tbox, t) for t in targets)) if targets else set()
        )
        for other in set(shapes.subjects(SH.targetClass, None)) - {shape}:
            if set(shapes.objects(other, SH.targetClass)) & scope:
                declared |= declared_paths(shapes, other)
        for other in set(shapes.subjects(SH.target, None)) - {shape}:
            if sparql_selects(shapes, tbox, other, targets):
                declared |= declared_paths(shapes, other)
        declared.discard(None)
        missing = sorted(short(shapes, p) for p in declared - allowed)
        extra = sorted(short(shapes, p) for p in allowed - declared)
        status = "ok" if not missing and not extra else "DRIFT"
        print(
            f"{status:5} {short(shapes, shape)}: {len(allowed)} listed, {len(declared)} declared"
            + (f"; declared but not listed {missing}" if missing else "")
            + (f"; listed but declared by no shape {extra}" if extra else "")
        )
        if status != "ok":
            failures.append(shape)
    for kind in sorted(leaf_record_kinds(tbox)):
        count = len(closed_targets.get(kind, []))
        if count != 1:
            print(
                f"DRIFT concrete record kind {short(tbox, kind)} has {count} closed shapes, wanted 1"
            )
            failures.append(kind)
    print(
        f"closure drift check: {len(closed)} closed shapes, {len(leaf_record_kinds(tbox))} concrete record kinds, {len(failures)} drifts"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
