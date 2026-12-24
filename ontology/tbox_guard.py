import sys
from pathlib import Path

import rdflib
from rdflib import BNode, Namespace
from rdflib.namespace import OWL, RDF, RDFS

HERE = Path(__file__).resolve().parent
OM = Namespace("https://w3id.org/vartari/ontology#")
PROV = Namespace("http://www.w3.org/ns/prov#")
EXPRESSION_PREDICATES = (
    OWL.intersectionOf,
    OWL.unionOf,
    OWL.complementOf,
    OWL.oneOf,
    OWL.onProperty,
    OWL.someValuesFrom,
    OWL.allValuesFrom,
    OWL.hasValue,
    OWL.hasSelf,
    OWL.minCardinality,
    OWL.maxCardinality,
    OWL.cardinality,
    OWL.minQualifiedCardinality,
    OWL.maxQualifiedCardinality,
    OWL.qualifiedCardinality,
)
CLASS_AXIOM_PREDICATES = (RDFS.subClassOf, OWL.equivalentClass, OWL.disjointWith)
ANNOTATION_PREDICATES = frozenset(
    {RDFS.label, RDFS.comment, RDFS.seeAlso, RDFS.isDefinedBy}
)
VERSION_ROOT = OM.hasEarlierVersion
VERSION_AXIOMS = frozenset(
    {
        (PROV.alternateOf, RDF.type, OWL.ObjectProperty),
        (OM.hasEarlierVersion, RDF.type, OWL.ObjectProperty),
        (OM.hasEarlierVersion, RDF.type, OWL.TransitiveProperty),
        (OM.hasEarlierVersion, RDFS.subPropertyOf, PROV.alternateOf),
        (OM.previousVersion, RDFS.subPropertyOf, OM.hasEarlierVersion),
    }
)


def show(tbox, term):
    return term.n3(tbox.namespace_manager)


def predicate_used(*predicates):
    def rule(tbox):
        return [
            f"{show(tbox, s)} {show(tbox, p)} {show(tbox, o)}"
            for p in predicates
            for s, o in tbox.subject_objects(p)
        ]

    return rule


def typed_as(*kinds):
    def rule(tbox):
        return [
            f"{show(tbox, s)} a {show(tbox, k)}"
            for k in kinds
            for s in tbox.subjects(RDF.type, k)
        ]

    return rule


def class_expressions(tbox):
    found = [
        f"{show(tbox, s)} a owl:Restriction"
        for s in tbox.subjects(RDF.type, OWL.Restriction)
    ]
    found += predicate_used(*EXPRESSION_PREDICATES)(tbox)
    found += [
        f"{show(tbox, s)} {show(tbox, p)} a blank class expression"
        for p in CLASS_AXIOM_PREDICATES
        for s, o in tbox.subject_objects(p)
        if isinstance(o, BNode)
    ]
    return found


def version_properties(tbox):
    return {VERSION_ROOT, *tbox.transitive_objects(VERSION_ROOT, RDFS.subPropertyOf)}


def version_axioms(tbox):
    properties = version_properties(tbox)
    found = []
    for s, p, o in tbox:
        if p in ANNOTATION_PREDICATES or (s not in properties and o not in properties):
            continue
        if (s, p, o) not in VERSION_AXIOMS:
            found.append(f"{show(tbox, s)} {show(tbox, p)} {show(tbox, o)}")
    return found


def add_triples(*triples):
    def mutate(tbox):
        for triple in triples:
            tbox.add(triple)

    return mutate


def add_restriction(tbox):
    node = BNode()
    tbox.add((OM.Quote, RDFS.subClassOf, node))
    tbox.add((node, RDF.type, OWL.Restriction))
    tbox.add((node, OWL.onProperty, OM.ofUnit))
    tbox.add((node, OWL.allValuesFrom, OM.DiscourseUnit))


def add_union(tbox):
    node, head = BNode(), BNode()
    tbox.add((OM.Quote, OWL.equivalentClass, node))
    tbox.add((node, OWL.unionOf, head))
    tbox.add((head, RDF.first, OM.DiscourseUnit))
    tbox.add((head, RDF.rest, RDF.nil))


def add_disjoint_properties(tbox):
    node = BNode()
    tbox.add((node, RDF.type, OWL.AllDisjointProperties))


RULES = [
    (
        "domain or range",
        predicate_used(RDFS.domain, RDFS.range),
        [
            add_triples((OM.ofUnit, RDFS.domain, OM.Quote)),
            add_triples((PROV.alternateOf, RDFS.range, PROV.Entity)),
        ],
    ),
    (
        "class expression or restriction",
        class_expressions,
        [add_restriction, add_union],
    ),
    (
        "owl:inverseOf",
        predicate_used(OWL.inverseOf),
        [add_triples((OM.ofUnit, OWL.inverseOf, OM.respondsTo))],
    ),
    (
        "property chain",
        predicate_used(OWL.propertyChainAxiom),
        [add_triples((OM.ofUnit, OWL.propertyChainAxiom, RDF.nil))],
    ),
    (
        "owl:hasKey",
        predicate_used(OWL.hasKey),
        [add_triples((OM.Quote, OWL.hasKey, RDF.nil))],
    ),
    (
        "symmetric or inverse-functional property",
        typed_as(OWL.SymmetricProperty, OWL.InverseFunctionalProperty),
        [
            add_triples((OM.respondsTo, RDF.type, OWL.SymmetricProperty)),
            add_triples((OM.ofUnit, RDF.type, OWL.InverseFunctionalProperty)),
        ],
    ),
    (
        "property disjointness",
        lambda tbox: (
            predicate_used(OWL.propertyDisjointWith)(tbox)
            + typed_as(OWL.AllDisjointProperties)(tbox)
        ),
        [
            add_triples((OM.ofUnit, OWL.propertyDisjointWith, OM.respondsTo)),
            add_disjoint_properties,
        ],
    ),
    (
        "new axiom on om:hasEarlierVersion or its super-properties",
        version_axioms,
        [
            add_triples((OM.hasEarlierVersion, RDF.type, OWL.IrreflexiveProperty)),
            add_triples((PROV.alternateOf, RDF.type, OWL.AsymmetricProperty)),
            add_triples((OM.otherVersion, RDFS.subPropertyOf, OM.hasEarlierVersion)),
        ],
    ),
]


def main():
    tbox_path = HERE / "memory.ttl"
    failures = 0
    for label, rule, mutations in RULES:
        problems = rule(rdflib.Graph().parse(tbox_path, format="turtle"))
        missed = 0
        for mutate in mutations:
            tbox = rdflib.Graph().parse(tbox_path, format="turtle")
            mutate(tbox)
            missed += 0 if rule(tbox) else 1
        status = "ok" if not problems and not missed else "FAIL"
        if status != "ok":
            failures += 1
        print(
            f"{status:4} no {label}"
            + (f": {problems}" if problems else "")
            + (
                f"; {missed} of {len(mutations)} negative controls NOT caught"
                if missed
                else ""
            )
        )
    print(
        f"TBox guard (MVP implementation decision 1, memory.ttl only): {len(RULES)} rules, "
        f"each with negative controls; {failures} failures"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
