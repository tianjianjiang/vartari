import sys
from pathlib import Path

import rdflib
from rdflib import Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, SH, SKOS

HERE = Path(__file__).resolve().parent
OM = Namespace("https://w3id.org/vartari/ontology#")
OBO = Namespace("http://purl.obolibrary.org/obo/")
PROV = Namespace("http://www.w3.org/ns/prov#")


def absent(*terms):
    def rule(tbox, shapes):
        return [
            f"{t.n3(tbox.namespace_manager)} is declared"
            for t in terms
            if (t, None, None) in tbox
        ]

    return rule


def add_triple(subject, predicate, obj, graph="tbox"):
    def mutate(tbox, shapes):
        (tbox if graph == "tbox" else shapes).add((subject, predicate, obj))

    return mutate


def scheme_is(scheme, *members):
    wanted = set(members)

    def rule(tbox, shapes):
        found = set(tbox.subjects(SKOS.inScheme, scheme))
        return (
            [
                f"{scheme.n3(tbox.namespace_manager)} has {sorted(str(m) for m in found ^ wanted)} beyond or missing from the decided list"
            ]
            if found != wanted
            else []
        )

    return rule


def drop_member(scheme, member):
    def mutate(tbox, shapes):
        tbox.remove((member, SKOS.inScheme, scheme))

    return mutate


def only_agent_under_prov_agent(tbox, shapes):
    below = set(tbox.transitive_subjects(RDFS.subClassOf, PROV.Agent)) - {
        PROV.Agent,
        OM.Agent,
    }
    return [
        f"{c.n3(tbox.namespace_manager)} is a subclass of prov:Agent"
        for c in sorted(below)
    ]


def no_unit_subclasses(tbox, shapes):
    return [
        f"{c.n3(tbox.namespace_manager)} is a subclass of om:DiscourseUnit"
        for c in tbox.subjects(RDFS.subClassOf, OM.DiscourseUnit)
    ]


def no_coordinate_or_container_class(tbox, shapes):
    classes = set(tbox.subjects(RDF.type, OWL.Class))
    return [
        f"{c.n3(tbox.namespace_manager)} is a coordinate or container class"
        for c in classes
        if isinstance(c, URIRef)
        and str(c).startswith(str(OM))
        and any(
            w in str(c).rsplit("#", 1)[-1].lower() for w in ("coordinate", "container")
        )
    ]


def relationship_type_class(tbox, shapes):
    return (
        []
        if (OM.RelationshipType, RDF.type, OWL.Class) in tbox
        else ["om:RelationshipType is not declared as a class"]
    )


CHANNELS = [OM.userChannel, OM.trustedToolChannel, OM.externalChannel, OM.modelChannel]
TRUST_PAIRS = {(a, b) for i, a in enumerate(CHANNELS) for b in CHANNELS[i:]}


def trust_pairs_exact(tbox, shapes):
    found = set(tbox.subject_objects(OM.trustAtLeast))
    return (
        [
            f"trustAtLeast pairs differ from the 10 decided pairs: {sorted((str(a), str(b)) for a, b in found ^ TRUST_PAIRS)}"
        ]
        if found != TRUST_PAIRS
        else []
    )


def no_kernel_pair(tbox, shapes):
    return [
        f"{a} trustAtLeast {b} involves the kernel channel"
        for a, b in tbox.subject_objects(OM.trustAtLeast)
        if OM.kernelChannel in (a, b)
    ]


def no_imports(tbox, shapes):
    return [f"owl:imports {o}" for o in tbox.objects(None, OWL.imports)]


def verification_strength_not_sepio(tbox, shapes):
    return [
        f"{s.n3(tbox.namespace_manager)} {p.n3(tbox.namespace_manager)} obo:SEPIO_0000132"
        for s, p, _ in tbox.triples((None, None, OBO.SEPIO_0000132))
    ] + (
        ["obo:SEPIO_0000132 is declared"]
        if (OBO.SEPIO_0000132, None, None) in tbox
        else []
    )


def no_domain_or_range(tbox, shapes):
    return [
        f"{s.n3(tbox.namespace_manager)} has {p.n3(tbox.namespace_manager)}"
        for p in (RDFS.domain, RDFS.range)
        for s in tbox.subjects(p, None)
        if str(s).startswith(str(OM))
    ]


def no_entailment(tbox, shapes):
    return [f"sh:entailment {o}" for o in shapes.objects(None, SH.entailment)]


def functional_set_from_table(tbox, shapes):
    wanted = set()
    for line in (
        (HERE / "decision-axioms.tsv").read_text(encoding="utf-8").splitlines()[1:]
    ):
        _, _, kind, subjects, _ = line.split("\t")
        if kind in ("functional-object", "functional-data"):
            wanted |= {OM[s.split(":", 1)[1]] for s in subjects.split()}
    found = set(tbox.subjects(RDF.type, OWL.FunctionalProperty))
    return (
        [
            f"functional axioms differ from decision-axioms.tsv: {sorted(str(x) for x in found ^ wanted)}"
        ]
        if found != wanted
        else []
    )


def remove_triple(subject, predicate, obj):
    def mutate(tbox, shapes):
        tbox.remove((subject, predicate, obj))

    return mutate


RULES = [
    (
        "C11",
        "plan:505",
        "no Evidence class",
        absent(OM.Evidence),
        add_triple(OM.Evidence, RDF.type, OWL.Class),
    ),
    (
        "C12",
        "plan:513",
        "no Authorization class",
        absent(OM.Authorization),
        add_triple(OM.Authorization, RDF.type, OWL.Class),
    ),
    (
        "C14 W03",
        "plan:545; plan:263",
        "only om:Agent under prov:Agent",
        only_agent_under_prov_agent,
        add_triple(OM.ModelCall, RDFS.subClassOf, PROV.Agent),
    ),
    (
        "C15",
        "plan:497; theory:376",
        "no subclasses of om:DiscourseUnit",
        no_unit_subclasses,
        add_triple(OM.TypedUnit, RDFS.subClassOf, OM.DiscourseUnit),
    ),
    (
        "C16",
        "plan:702",
        "no coordinate or container class",
        no_coordinate_or_container_class,
        add_triple(OM.ContainerReference, RDF.type, OWL.Class),
    ),
    (
        "C18",
        "plan:663",
        "relationship-type class exists",
        relationship_type_class,
        remove_triple(OM.RelationshipType, RDF.type, OWL.Class),
    ),
    (
        "C20",
        "theory:396",
        "channel scheme is the five channels",
        scheme_is(OM.channels, *CHANNELS, OM.kernelChannel),
        drop_member(OM.channels, OM.kernelChannel),
    ),
    (
        "C21",
        "plan:497",
        "form scheme is the seven forms",
        scheme_is(
            OM.forms,
            OM.typedForm,
            OM.pastedForm,
            OM.fileForm,
            OM.webPageForm,
            OM.toolOutputForm,
            OM.modelOutputForm,
            OM.confirmationActForm,
        ),
        drop_member(OM.forms, OM.fileForm),
    ),
    (
        "C22",
        "plan:537; plan:655",
        "assumption-kind scheme is the six kinds",
        scheme_is(
            OM.assumptionKinds,
            OM.upstreamAccepted,
            OM.ontologyVersionCurrent,
            OM.codeVersion,
            OM.interpretationFidelity,
            OM.worldAssumption,
            OM.environmentAssumption,
        ),
        drop_member(OM.assumptionKinds, OM.environmentAssumption),
    ),
    (
        "C24",
        "plan:303",
        "verification-strength scheme is the five levels",
        scheme_is(
            OM.verificationStrengths,
            OM.saidSo,
            OM.unitTest,
            OM.propertyTest,
            OM.boundedModelCheck,
            OM.proof,
        ),
        drop_member(OM.verificationStrengths, OM.proof),
    ),
    (
        "C26",
        "plan:476",
        "no stored acceptance time",
        absent(OM.acceptanceTime),
        add_triple(OM.acceptanceTime, RDF.type, OWL.DatatypeProperty),
    ),
    (
        "C29",
        "plan:687",
        "no om:confidence, om:about, om:statement",
        absent(OM.confidence, OM.about, OM.statement),
        add_triple(OM.confidence, RDF.type, OWL.DatatypeProperty),
    ),
    (
        "C30",
        "plan:569",
        "no dependsOn",
        absent(OM.dependsOn),
        add_triple(OM.dependsOn, RDF.type, OWL.ObjectProperty),
    ),
    (
        "C31",
        "theory:420",
        "no producedIn",
        absent(OM.producedIn),
        add_triple(OM.producedIn, RDF.type, OWL.ObjectProperty),
    ),
    (
        "P03",
        "plan:561",
        "quote-role scheme is content and reference context",
        scheme_is(OM.quoteRoles, OM.contentQuote, OM.referenceContext),
        drop_member(OM.quoteRoles, OM.referenceContext),
    ),
    (
        "P15",
        "plan:711",
        "trustAtLeast is exactly the 10 decided pairs",
        trust_pairs_exact,
        remove_triple(OM.externalChannel, OM.trustAtLeast, OM.modelChannel),
    ),
    (
        "P16",
        "plan:711",
        "the kernel channel takes part in no pair",
        no_kernel_pair,
        add_triple(OM.kernelChannel, OM.trustAtLeast, OM.kernelChannel),
    ),
    (
        "P26",
        "plan:647; plan:655",
        "no owl:imports",
        no_imports,
        add_triple(
            URIRef("https://w3id.org/vartari/ontology"),
            OWL.imports,
            URIRef("http://www.w3.org/2006/time"),
        ),
    ),
    (
        "P34",
        "plan:655",
        "verification strength is not SEPIO evidence_line_strength",
        verification_strength_not_sepio,
        add_triple(OM.verificationStrength, OWL.equivalentProperty, OBO.SEPIO_0000132),
    ),
    (
        "P76",
        "plan:331; plan:284; plan:286",
        "check-outcome scheme is passed, failed, timed out",
        scheme_is(OM.checkOutcomes, OM.passed, OM.failed, OM.timedOut),
        drop_member(OM.checkOutcomes, OM.timedOut),
    ),
    (
        "P04 P06 P08 P09 P10 E10",
        "plan:561; plan:563; plan:593; theory:431",
        "functional axioms are exactly those in decision-axioms.tsv",
        functional_set_from_table,
        add_triple(OM.channel, RDF.type, OWL.FunctionalProperty),
    ),
    (
        "P94",
        "plan:291; plan:333",
        "no rdfs:domain or rdfs:range on om: properties",
        no_domain_or_range,
        add_triple(OM.channel, RDFS.domain, OM.Record),
    ),
    (
        "P97",
        "plan:331; plan:334",
        "the shapes graph declares no sh:entailment",
        no_entailment,
        add_triple(
            URIRef("https://w3id.org/vartari/shapes#"),
            SH.entailment,
            Literal("rdfs"),
            graph="shapes",
        ),
    ),
]


def load(tbox_path, shapes_path):
    return rdflib.Graph().parse(tbox_path, format="turtle"), rdflib.Graph().parse(
        shapes_path, format="turtle"
    )


def main():
    tbox_path, shapes_path = HERE / "memory.ttl", HERE / "shapes.ttl"
    failures = 0
    for source, locator, label, rule, mutate in RULES:
        tbox, shapes = load(tbox_path, shapes_path)
        problems = rule(tbox, shapes)
        mutate(tbox, shapes)
        control_caught = bool(rule(tbox, shapes))
        status = "ok" if not problems and control_caught else "FAIL"
        if status != "ok":
            failures += 1
        print(
            f"{status:4} {source} ({locator}) {label}"
            + (f": {problems}" if problems else "")
            + ("" if control_caught else "; negative control NOT caught")
        )
    print(
        f"TBox lint: {len(RULES)} rules, each with a negative control; {failures} failures"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
