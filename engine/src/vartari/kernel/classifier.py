from collections.abc import Iterable

import rdflib
from rdflib import OWL, RDF, RDFS, BNode, Literal, URIRef
from rdflib.collection import Collection
from rdflib.term import Node

from vartari.kernel.khop import VOCABULARY_NAMESPACES, is_vocabulary
from vartari.kernel.tbox import OM, TboxFacts
from vartari.store.closure import ClosureChange

SCHEMA_CHANGE = "schema-change"
OUTSIDE_RL = "outside-rl"
RL_NOT_LOCAL = "rl-not-local"
EQUALITY_GUARD = "equality-guard"
PUNNING_BY_DELTA = "punning-by-delta"
WORK_BOUND = "work-bound"
REASON_ORDER = (SCHEMA_CHANGE, OUTSIDE_RL, RL_NOT_LOCAL, EQUALITY_GUARD, PUNNING_BY_DELTA, WORK_BOUND)
SCHEMA_PREDICATES = frozenset(
    {
        RDFS.subClassOf,
        RDFS.subPropertyOf,
        RDFS.domain,
        RDFS.range,
        OWL.equivalentClass,
        OWL.equivalentProperty,
        OWL.disjointWith,
        OWL.propertyDisjointWith,
        OWL.inverseOf,
        OWL.propertyChainAxiom,
        OWL.hasKey,
        OWL.disjointUnionOf,
        OWL.imports,
    }
)
CLASS_DEFINITION_PREDICATES = frozenset(
    {
        OWL.complementOf,
        OWL.intersectionOf,
        OWL.unionOf,
        OWL.oneOf,
        OWL.onProperty,
        OWL.datatypeComplementOf,
        OWL.onDatatype,
        OWL.withRestrictions,
    }
)
SCHEMA_TYPES = frozenset(
    {
        OWL.Class,
        RDFS.Class,
        OWL.ObjectProperty,
        OWL.DatatypeProperty,
        OWL.AnnotationProperty,
        RDF.Property,
        OWL.FunctionalProperty,
        OWL.InverseFunctionalProperty,
        OWL.TransitiveProperty,
        OWL.SymmetricProperty,
        OWL.AsymmetricProperty,
        OWL.ReflexiveProperty,
        OWL.IrreflexiveProperty,
        OWL.AllDisjointClasses,
        OWL.AllDisjointProperties,
        OWL.Ontology,
        RDFS.Datatype,
    }
)
EQUALITY_PREDICATES = (OWL.sameAs, OWL.differentFrom)
NEGATIVE_ASSERTION_ENDS = (OWL.sourceIndividual, OWL.targetIndividual)
DISTINCT_MEMBER_LISTS = (OWL.members, OWL.distinctMembers)
MAX_CARDINALITIES = (OWL.maxCardinality, OWL.maxQualifiedCardinality)
UNSUPPORTED_RESTRICTIONS = (
    OWL.someValuesFrom,
    OWL.minCardinality,
    OWL.minQualifiedCardinality,
    OWL.cardinality,
    OWL.qualifiedCardinality,
    OWL.hasSelf,
)
OUTSIDE_SUPER_CLASS = (OWL.unionOf, OWL.oneOf, *UNSUPPORTED_RESTRICTIONS)
RELATIONSHIP_TYPE_PATTERN = (OM.relationshipType, OM.RelationshipSituation, OM.RelationshipType)
SHACL_INSTANCE_VALUED_PREDICATES = frozenset({OM.dialogueAct})


def members(graph: rdflib.Graph, head: Node) -> list[Node]:
    return list(Collection(graph, head))


def cardinality(graph: rdflib.Graph, node: Node) -> int | None:
    for predicate in MAX_CARDINALITIES:
        value = graph.value(node, predicate)
        if isinstance(value, Literal):
            return int(value.toPython())
    return None


def is_named_class(node: Node) -> bool:
    return isinstance(node, URIRef) and node != OWL.Thing


def sub_class_expression(graph: rdflib.Graph, node: Node) -> bool:
    if isinstance(node, URIRef):
        return node != OWL.Thing
    if not isinstance(node, BNode):
        return False
    for list_predicate in (OWL.intersectionOf, OWL.unionOf):
        head = graph.value(node, list_predicate)
        if head is not None:
            return all(sub_class_expression(graph, member) for member in members(graph, head))
    if graph.value(node, OWL.oneOf) is not None or graph.value(node, OWL.hasValue) is not None:
        return True
    filler = graph.value(node, OWL.someValuesFrom)
    if filler is not None:
        return filler == OWL.Thing or sub_class_expression(graph, filler)
    return False


def super_class_expression(graph: rdflib.Graph, node: Node) -> bool:
    if isinstance(node, URIRef):
        return node != OWL.Thing
    if not isinstance(node, BNode):
        return False
    head = graph.value(node, OWL.intersectionOf)
    if head is not None:
        return all(super_class_expression(graph, member) for member in members(graph, head))
    complement = graph.value(node, OWL.complementOf)
    if complement is not None:
        return sub_class_expression(graph, complement)
    return super_class_restriction(graph, node)


def super_class_restriction(graph: rdflib.Graph, node: Node) -> bool:
    if any(graph.value(node, predicate) is not None for predicate in OUTSIDE_SUPER_CLASS):
        return False
    filler = graph.value(node, OWL.allValuesFrom)
    if filler is not None:
        return isinstance(filler, URIRef) or super_class_expression(graph, filler)
    if graph.value(node, OWL.hasValue) is not None:
        return True
    return cardinality(graph, node) in (0, 1)


def local_filler(graph: rdflib.Graph, filler: Node) -> bool:
    if is_named_class(filler):
        return True
    head = graph.value(filler, OWL.intersectionOf)
    if head is not None:
        return all(is_named_class(member) for member in members(graph, head))
    return is_named_class(graph.value(filler, OWL.complementOf))


def not_local(graph: rdflib.Graph, node: Node) -> bool:
    if not isinstance(node, BNode):
        return False
    head = graph.value(node, OWL.intersectionOf)
    if head is not None:
        return any(not_local(graph, member) for member in members(graph, head))
    complement = graph.value(node, OWL.complementOf)
    if complement is not None:
        return not is_named_class(complement)
    if graph.value(node, OWL.hasValue) is not None:
        return True
    if cardinality(graph, node) == 1:
        return True
    filler = graph.value(node, OWL.allValuesFrom)
    if filler is not None:
        return not local_filler(graph, filler)
    return False


def expression_nodes(delta: rdflib.Graph) -> set[Node]:
    pending = [obj for obj in delta.objects(None, RDF.type) if isinstance(obj, BNode)]
    found: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in found:
            continue
        found.add(node)
        pending.extend(obj for obj in delta.objects(node, None) if isinstance(obj, BNode))
    return found


def schema_change(delta: rdflib.Graph) -> bool:
    expressions = expression_nodes(delta)
    for subject, predicate, obj in delta:
        if predicate in SCHEMA_PREDICATES:
            return True
        if predicate in CLASS_DEFINITION_PREDICATES and isinstance(subject, URIRef):
            return True
        if predicate == RDF.type and obj in SCHEMA_TYPES and subject not in expressions:
            return True
    return False


def class_expressions(delta: rdflib.Graph) -> list[Node]:
    return [obj for obj in delta.objects(None, RDF.type) if isinstance(obj, BNode)]


def guarded_term(term: Node, facts: TboxFacts) -> bool:
    return isinstance(term, (Literal, BNode)) or term in facts.classes or term in facts.properties


def equality_guard(delta: rdflib.Graph, facts: TboxFacts) -> bool:
    for predicate in EQUALITY_PREDICATES:
        for subject, obj in delta.subject_objects(predicate):
            if guarded_term(subject, facts) or guarded_term(obj, facts):
                return True
    for predicate in NEGATIVE_ASSERTION_ENDS:
        if any(guarded_term(obj, facts) for obj in delta.objects(None, predicate)):
            return True
    for predicate in DISTINCT_MEMBER_LISTS:
        for head in delta.objects(None, predicate):
            if any(guarded_term(member, facts) for member in members(delta, head)):
                return True
    return False


def is_vocabulary_predicate(predicate: Node) -> bool:
    return isinstance(predicate, URIRef) and str(predicate).startswith(VOCABULARY_NAMESPACES)


def decision_48_pattern(subject: Node, predicate: Node, obj: Node, graph: rdflib.Graph) -> bool:
    relationship_type, situation, type_class = RELATIONSHIP_TYPE_PATTERN
    return (
        predicate == relationship_type
        and (subject, RDF.type, situation) in graph
        and (obj, RDF.type, type_class) in graph
    )


def punning_by_delta(delta: rdflib.Graph, facts: TboxFacts, source: rdflib.Graph) -> bool:
    punnable = facts.classes | facts.properties
    for subject, predicate, obj in delta:
        if predicate == RDF.type and subject in punnable and not is_vocabulary(obj):
            return True
        if is_vocabulary_predicate(predicate) or predicate in EQUALITY_PREDICATES:
            continue
        if subject in punnable:
            return True
        if predicate in SHACL_INSTANCE_VALUED_PREDICATES:
            continue
        if obj in punnable and not decision_48_pattern(subject, predicate, obj, source):
            return True
    return False


def ordered(reasons: Iterable[str]) -> tuple[str, ...]:
    found = set(reasons)
    return tuple(reason for reason in REASON_ORDER if reason in found)


def classify_delta(delta: rdflib.Graph, facts: TboxFacts, source: rdflib.Graph | None = None) -> tuple[str, ...]:
    reasons: list[str] = []
    if schema_change(delta):
        reasons.append(SCHEMA_CHANGE)
    expressions = class_expressions(delta)
    if any(not super_class_expression(delta, node) for node in expressions):
        reasons.append(OUTSIDE_RL)
    elif any(not_local(delta, node) for node in expressions):
        reasons.append(RL_NOT_LOCAL)
    if equality_guard(delta, facts):
        reasons.append(EQUALITY_GUARD)
    if punning_by_delta(delta, facts, delta if source is None else source):
        reasons.append(PUNNING_BY_DELTA)
    return ordered(reasons)


def work_bound_reasons(change: ClosureChange, bound: int | None) -> tuple[str, ...]:
    if bound is not None and change.rows_touched > bound:
        return (WORK_BOUND,)
    return ()
