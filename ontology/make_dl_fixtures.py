import itertools
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE = HERE / "decision-axioms.tsv"
LISTING = "controls.tsv"
PREFIXES = """@prefix om: <https://w3id.org/vartari/ontology#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix ctl: <https://w3id.org/vartari/dl-control#> .

"""
REUSED_PREFIXES = {
    "gist": "https://w3id.org/semanticarts/ns/ontology/gist/",
}
INCONSISTENT = "inconsistent"
CONSISTENT = "consistent"


def with_prefixes(body):
    reused = "".join(
        f"@prefix {name}: <{namespace}> .\n"
        for name, namespace in REUSED_PREFIXES.items()
        if f"{name}:" in body
    )
    return PREFIXES.removesuffix("\n") + reused + "\n" + body


def local(term):
    return term.split(":", 1)[1]


def negative_assertion(prop, source, target):
    return f"[] a owl:NegativePropertyAssertion ; owl:sourceIndividual {source} ; owl:assertionProperty {prop} ; owl:targetIndividual {target} .\n"


def two_distinct_objects(prop):
    return f"ctl:x {prop} ctl:first , ctl:second .\nctl:first owl:differentFrom ctl:second .\n"


def chain(prop):
    return f"ctl:x {prop} ctl:y .\nctl:y {prop} ctl:z .\n" + negative_assertion(
        prop, "ctl:x", "ctl:z"
    )


def outside(cls, superclass):
    return f"ctl:x a {cls} , [ a owl:Class ; owl:complementOf {superclass} ] .\n"


def controls_for(kind, subjects, obj):
    if kind == "subclass-of":
        return [
            (f"subclass-{local(s)}-{local(obj)}", outside(s, obj), INCONSISTENT)
            for s in subjects
        ]
    if kind == "not-subclass-of":
        return [
            (f"not-subclass-{local(s)}-{local(obj)}", outside(s, obj), CONSISTENT)
            for s in subjects
        ]
    if kind == "disjoint-group":
        return [
            (f"disjoint-{local(a)}-{local(b)}", f"ctl:x a {a} , {b} .\n", INCONSISTENT)
            for a, b in itertools.combinations(subjects, 2)
        ]
    if kind == "not-disjoint-group":
        return [
            (
                "not-disjoint-" + "-".join(local(s) for s in subjects),
                f"ctl:x a {' , '.join(subjects)} .\n",
                CONSISTENT,
            )
        ]
    if kind == "functional-object":
        return [
            (f"functional-{local(p)}", two_distinct_objects(p), INCONSISTENT)
            for p in subjects
        ]
    if kind == "functional-data":
        return [
            (
                f"functional-{local(p)}",
                f'ctl:x {p} "first value" , "second value" .\n',
                INCONSISTENT,
            )
            for p in subjects
        ]
    if kind == "not-functional":
        return [
            (f"not-functional-{local(p)}", two_distinct_objects(p), CONSISTENT)
            for p in subjects
        ]
    if kind == "irreflexive":
        return [
            (f"irreflexive-{local(p)}", f"ctl:x {p} ctl:x .\n", INCONSISTENT)
            for p in subjects
        ]
    if kind == "asymmetric":
        return [
            (
                f"asymmetric-{local(p)}",
                f"ctl:x {p} ctl:y .\nctl:y {p} ctl:x .\n",
                INCONSISTENT,
            )
            for p in subjects
        ]
    if kind == "transitive":
        return [(f"transitive-{local(p)}", chain(p), INCONSISTENT) for p in subjects]
    if kind == "not-transitive":
        return [(f"not-transitive-{local(p)}", chain(p), CONSISTENT) for p in subjects]
    if kind == "subproperty-of":
        return [
            (
                f"subproperty-{local(p)}-{local(obj)}",
                f"ctl:x {p} ctl:y .\n" + negative_assertion(obj, "ctl:x", "ctl:y"),
                INCONSISTENT,
            )
            for p in subjects
        ]
    sys.exit(f"{TABLE.name}: unknown kind {kind}")


def controls(folder):
    rows = TABLE.read_text(encoding="utf-8").splitlines()[1:]
    found = {}
    for number, line in enumerate(rows, start=2):
        if not line.strip():
            continue
        source, locator, kind, subjects, obj = line.split("\t")
        generated = controls_for(kind, subjects.split(), obj)
        if not generated:
            sys.exit(f"{TABLE.name}:{number}: the row generates no control")
        for name, body, expected in generated:
            path = folder / f"dl-{source}-{name}.ttl"
            if path.name in found:
                sys.exit(f"{TABLE.name}:{number}: duplicate control {path.name}")
            found[path.name] = (path, with_prefixes(body), expected, source, locator)
    return found


def generate(folder):
    wanted = controls(folder)
    rows = []
    for path, text, expected, source, locator in wanted.values():
        path.write_text(text, encoding="utf-8")
        rows.append(f"{path}\t{expected}\t{source}\t{locator}\n")
    (folder / LISTING).write_text("".join(rows), encoding="utf-8")
    print(f"DL controls: {len(wanted)} generated from {TABLE.name}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {Path(__file__).name} FOLDER")
    generate(Path(sys.argv[1]).resolve())
