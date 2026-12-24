import rdflib
from rdflib import OWL, RDF, BNode, URIRef

from vartari.kernel.out_of_graph import Violation
from vartari.store.ntriples import SKOLEM_PATH, iri_value, is_iri_term, parse_ntriples

PROFILE_CLASS_EXPRESSION = "profile-class-expression"
PROFILE_EQUALITY = "profile-equality"
PROFILE_FUNCTIONAL = "profile-functional"
PROFILE_SKOLEM = "profile-skolem"
PROFILE_CHECKS = (PROFILE_CLASS_EXPRESSION, PROFILE_EQUALITY, PROFILE_FUNCTIONAL, PROFILE_SKOLEM)
EQUALITY_PREDICATES = frozenset(
    {
        OWL.sameAs,
        OWL.differentFrom,
        OWL.distinctMembers,
        OWL.sourceIndividual,
        OWL.assertionProperty,
        OWL.targetIndividual,
        OWL.targetValue,
    }
)
EQUALITY_TYPES = frozenset({OWL.NegativePropertyAssertion, OWL.AllDifferent})


def class_expression_violations(delta: rdflib.Graph) -> list[Violation]:
    return [
        Violation(PROFILE_CLASS_EXPRESSION, "rdf:type names a class expression, not a named class", str(subject))
        for subject, kind in sorted(delta.subject_objects(RDF.type), key=str)
        if isinstance(kind, BNode)
    ]


def equality_violations(delta: rdflib.Graph) -> list[Violation]:
    found = {
        (str(subject), f"{predicate} is outside the MVP write profile")
        for subject, predicate, obj in delta
        if predicate in EQUALITY_PREDICATES or (predicate == RDF.type and obj in EQUALITY_TYPES)
    }
    return [Violation(PROFILE_EQUALITY, detail, focus) for focus, detail in sorted(found)]


def functional_violations(delta: rdflib.Graph, source: rdflib.Graph, functional: frozenset[URIRef]) -> list[Violation]:
    pairs = sorted(
        {(subject, predicate) for subject, predicate in delta.subject_predicates() if predicate in functional}
    )
    violations = []
    for subject, predicate in pairs:
        values = set(source.objects(subject, predicate))
        if len(values) > 1:
            listed = ", ".join(sorted(value.n3() for value in values))
            detail = f"{predicate} is functional and has {len(values)} values: {listed}"
            violations.append(Violation(PROFILE_FUNCTIONAL, detail, str(subject)))
    return violations


def foreign_skolems(content: bytes, owner_iri: str) -> list[str]:
    own = f"{owner_iri}{SKOLEM_PATH}"
    return sorted(
        {
            iri
            for triple in parse_ntriples(content)
            for term in triple
            if is_iri_term(term) and SKOLEM_PATH in (iri := iri_value(term)) and not iri.startswith(own)
        }
    )


def skolem_violations(content: bytes, owner_iri: str) -> list[Violation]:
    return [
        Violation(PROFILE_SKOLEM, f"the skolem IRI is not under the record's own IRI {owner_iri}", iri)
        for iri in foreign_skolems(content, owner_iri)
    ]


def profile_violations(
    delta: rdflib.Graph,
    source: rdflib.Graph,
    content: bytes,
    owner_iri: str,
    functional: frozenset[URIRef],
) -> list[Violation]:
    return [
        *class_expression_violations(delta),
        *equality_violations(delta),
        *functional_violations(delta, source, functional),
        *skolem_violations(content, owner_iri),
    ]
