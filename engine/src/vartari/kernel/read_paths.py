import itertools
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import rdflib
from rdflib import OWL, RDF, RDFS, BNode, Literal, URIRef, Variable
from rdflib.collection import Collection
from rdflib.namespace import SH
from rdflib.paths import AlternativePath, InvPath, MulPath, NegatedPath, SequencePath
from rdflib.plugins.sparql import prepareQuery
from rdflib.plugins.sparql.algebra import translateGroupGraphPattern
from rdflib.plugins.sparql.parserutils import CompValue
from rdflib.term import Node

THIS = Variable("this")
MAX_SHAPE_DEPTH = 15
TARGET_PREDICATES = (SH.targetClass, SH.targetNode, SH.targetObjectsOf, SH.targetSubjectsOf, SH.target)
NESTED_SHAPE_PREDICATES = (SH.node, SH["not"], SH.qualifiedValueShape, SH.property)
SHAPE_LIST_PREDICATES = (SH["and"], SH["or"], SH.xone)
FOCUS_COMPARISON_PREDICATES = (SH.disjoint, SH.lessThan, SH.lessThanOrEquals, SH.equals)
EXISTS_BUILTINS = ("Builtin_EXISTS", "Builtin_NOTEXISTS")
UNTRANSLATED_GROUP = "GroupGraphPatternSub"
CLOSURE_PATH_PREDICATES = (SH.zeroOrMorePath, SH.oneOrMorePath, SH.zeroOrOnePath)


@dataclass(frozen=True)
class Step:
    predicate: URIRef | None
    inverse: bool = False
    closure: bool = False

    def inverted(self) -> "Step":
        return Step(self.predicate, not self.inverse, self.closure)

    def matches(self, predicate: Node) -> bool:
        return self.predicate is None or self.predicate == predicate


ReadPath = tuple[Step, ...]
TYPE_STEP = Step(RDF.type)
SUBCLASS_CLOSURE_STEP = Step(RDFS.subClassOf, closure=True)
ANY_OUTGOING_STEP = Step(None)


def invert_path(path: ReadPath) -> ReadPath:
    return tuple(step.inverted() for step in reversed(path))


def prefixes_of(path: ReadPath) -> Iterator[ReadPath]:
    for end in range(1, len(path) + 1):
        yield path[:end]


def as_closure(alternatives: list[ReadPath]) -> list[ReadPath]:
    if any(len(alternative) != 1 for alternative in alternatives):
        raise ValueError("closure paths over a sequence are not supported by the read-path analysis")
    return [(Step(alternative[0].predicate, alternative[0].inverse, closure=True),) for alternative in alternatives]


def sequence_of(parts: list[list[ReadPath]]) -> list[ReadPath]:
    return [tuple(itertools.chain.from_iterable(choice)) for choice in itertools.product(*parts)]


def shacl_path_alternatives(shapes: rdflib.Graph, path: Node) -> list[ReadPath]:
    if isinstance(path, URIRef):
        return [(Step(path),)]
    inverse = shapes.value(path, SH.inversePath)
    if inverse is not None:
        return [invert_path(alternative) for alternative in shacl_path_alternatives(shapes, inverse)]
    for closure_predicate in CLOSURE_PATH_PREDICATES:
        inner = shapes.value(path, closure_predicate)
        if inner is not None:
            return as_closure(shacl_path_alternatives(shapes, inner))
    alternatives = shapes.value(path, SH.alternativePath)
    if alternatives is not None:
        return [a for member in Collection(shapes, alternatives) for a in shacl_path_alternatives(shapes, member)]
    if shapes.value(path, RDF.first) is not None:
        return sequence_of([shacl_path_alternatives(shapes, member) for member in Collection(shapes, path)])
    raise ValueError(f"unsupported SHACL path {path}")


def sparql_path_alternatives(predicate: object) -> list[ReadPath]:
    if isinstance(predicate, URIRef):
        return [(Step(predicate),)]
    if isinstance(predicate, (Variable, NegatedPath)):
        return [(ANY_OUTGOING_STEP,)]
    if isinstance(predicate, InvPath):
        return [invert_path(alternative) for alternative in sparql_path_alternatives(predicate.arg)]
    if isinstance(predicate, SequencePath):
        return sequence_of([sparql_path_alternatives(member) for member in predicate.args])
    if isinstance(predicate, AlternativePath):
        return [a for member in predicate.args for a in sparql_path_alternatives(member)]
    if isinstance(predicate, MulPath):
        return as_closure(sparql_path_alternatives(predicate.path))
    raise ValueError(f"unsupported SPARQL predicate {predicate!r}")


def sparql_prefix_header(shapes: rdflib.Graph) -> str:
    lines = set()
    for declaration in shapes.objects(None, SH.declare):
        prefix = shapes.value(declaration, SH.prefix)
        namespace = shapes.value(declaration, SH.namespace)
        if prefix is not None and namespace is not None:
            lines.add(f"PREFIX {prefix}: <{namespace}>")
    return "\n".join(sorted(lines)) + "\n"


QueryTriples = frozenset[tuple[Node, object, Node]]


def union_branches(node: object) -> set[QueryTriples]:
    if isinstance(node, CompValue):
        if node.name == "BGP":
            return {frozenset(node["triples"])}
        if node.name == "Union":
            return union_branches(node["p1"]) | union_branches(node["p2"])
        if node.name in EXISTS_BUILTINS and node["graph"].name == UNTRANSLATED_GROUP:
            return union_branches(translateGroupGraphPattern(node["graph"]))
        return joined_branches(node.values())
    if isinstance(node, (list, tuple)):
        return joined_branches(node)
    return {frozenset()}


def joined_branches(parts: Iterable[object]) -> set[QueryTriples]:
    joined: set[QueryTriples] = {frozenset()}
    for part in parts:
        joined = {left | right for left, right in itertools.product(joined, union_branches(part))}
    return joined


@dataclass(frozen=True)
class QueryPattern:
    subject: Node
    alternatives: tuple[ReadPath, ...]
    object: Node

    def inverted(self) -> "QueryPattern":
        return QueryPattern(self.object, tuple(invert_path(path) for path in self.alternatives), self.subject)


def query_patterns(select: str, prefix_header: str) -> list[set[QueryPattern]]:
    algebra = prepareQuery(prefix_header + select).algebra
    return [
        {QueryPattern(s, tuple(sparql_path_alternatives(p)), o) for s, p, o in branch}
        for branch in union_branches(algebra)
    ]


def is_variable(term: Node) -> bool:
    return isinstance(term, Variable)


def read_away_from(anchor: Variable, patterns: set[QueryPattern]) -> set[QueryPattern]:
    pending = set(patterns)
    distances: dict[Node, int] = {anchor: 0}
    outward: set[QueryPattern] = set()
    while pending:
        by_subject = {pattern for pattern in pending if pattern.subject in distances}
        by_object = {pattern for pattern in pending if pattern.object in distances}
        if not by_subject and not by_object:
            raise ValueError(f"patterns not connected to ${anchor}: {pending}")
        nearest = min((distances[pattern.object] for pattern in by_object), default=0)
        taken = by_subject or {pattern for pattern in by_object if distances[pattern.object] == nearest}
        reached = by_subject or {pattern.inverted() for pattern in taken}
        pending -= taken
        outward |= reached
        ends: dict[Node, int] = {}
        for pattern in reached:
            distance = distances[pattern.subject] + min(len(path) for path in pattern.alternatives)
            if is_variable(pattern.object):
                ends[pattern.object] = min(distance, ends.get(pattern.object, distance))
        distances = ends | distances
    return outward


def routes_from(anchor: Variable, outward: set[QueryPattern]) -> set[ReadPath]:
    found: set[ReadPath] = set()
    routes: list[tuple[Node, ReadPath, frozenset[Node]]] = [(anchor, (), frozenset({anchor}))]
    while routes:
        start, route, visited = routes.pop()
        for pattern in outward:
            if pattern.subject != start:
                continue
            for alternative in pattern.alternatives:
                found.update(route + prefix for prefix in prefixes_of(alternative))
                if is_variable(pattern.object) and pattern.object not in visited:
                    routes.append((pattern.object, route + alternative, visited | {pattern.object}))
    return found


def sparql_read_paths(select: str, prefix_header: str, anchor: Variable = THIS) -> set[ReadPath]:
    found: set[ReadPath] = set()
    for patterns in query_patterns(select, prefix_header):
        if any(not is_variable(pattern.subject) and not is_variable(pattern.object) for pattern in patterns):
            raise ValueError(f"constant-only pattern in {select!r} is not supported")
        found |= routes_from(anchor, read_away_from(anchor, patterns))
    return found


def top_level_shapes(shapes: rdflib.Graph) -> set[Node]:
    targeted = {subject for predicate in TARGET_PREDICATES for subject in shapes.subjects(predicate, None)}
    implicit = {
        subject
        for subject in shapes.subjects(RDF.type, SH.NodeShape)
        if (subject, RDF.type, RDFS.Class) in shapes or (subject, RDF.type, OWL.Class) in shapes
    }
    return targeted | implicit


def target_read_paths(shapes: rdflib.Graph, shape: Node, prefix_header: str) -> set[ReadPath]:
    found: set[ReadPath] = set()
    if any(shapes.objects(shape, SH.targetClass)) or (shape, RDF.type, RDFS.Class) in shapes:
        found.update({(TYPE_STEP,), (TYPE_STEP, SUBCLASS_CLOSURE_STEP)})
    for predicate in shapes.objects(shape, SH.targetSubjectsOf):
        found.add((Step(predicate),))
    for predicate in shapes.objects(shape, SH.targetObjectsOf):
        found.add((Step(predicate, inverse=True),))
    for target in shapes.objects(shape, SH.target):
        for select in shapes.objects(target, SH.select):
            found.update(sparql_read_paths(str(select), prefix_header))
    return found


def shape_read_paths(
    shapes: rdflib.Graph, shape: Node, prefix: ReadPath, prefix_header: str, depth: int = 0
) -> set[ReadPath]:
    if depth > MAX_SHAPE_DEPTH:
        raise ValueError(f"shape nesting deeper than {MAX_SHAPE_DEPTH} at {shape}")
    found, value_prefixes = path_read_paths(shapes, shape, prefix)
    found |= focus_read_paths(shapes, shape, prefix, prefix_header)
    steps = value_steps(shapes, shape)
    for value_prefix in value_prefixes:
        found.update(value_prefix + step for step in steps)
        for nested in nested_shapes(shapes, shape):
            found.update(shape_read_paths(shapes, nested, value_prefix, prefix_header, depth + 1))
    return found


def path_read_paths(shapes: rdflib.Graph, shape: Node, prefix: ReadPath) -> tuple[set[ReadPath], list[ReadPath]]:
    path_node = shapes.value(shape, SH.path)
    if path_node is None:
        return set(), [prefix]
    found: set[ReadPath] = set()
    value_prefixes = []
    for alternative in shacl_path_alternatives(shapes, path_node):
        found.update(prefix + part for part in prefixes_of(alternative))
        value_prefixes.append(prefix + alternative)
    return found, value_prefixes


def focus_read_paths(shapes: rdflib.Graph, shape: Node, prefix: ReadPath, prefix_header: str) -> set[ReadPath]:
    found = {
        prefix + (Step(compared),)
        for predicate in FOCUS_COMPARISON_PREDICATES
        for compared in shapes.objects(shape, predicate)
    }
    for select_holder in shapes.objects(shape, SH.sparql):
        for select in shapes.objects(select_holder, SH.select):
            found.update(prefix + path for path in sparql_read_paths(str(select), prefix_header))
    return found


def value_steps(shapes: rdflib.Graph, shape: Node) -> list[ReadPath]:
    steps: list[ReadPath] = []
    if any(shapes.objects(shape, SH["class"])):
        steps.extend([(TYPE_STEP,), (TYPE_STEP, SUBCLASS_CLOSURE_STEP)])
    closed = shapes.value(shape, SH.closed)
    if isinstance(closed, Literal) and closed.toPython() is True:
        steps.append((ANY_OUTGOING_STEP,))
    return steps


def nested_shapes(shapes: rdflib.Graph, shape: Node) -> Iterator[Node]:
    for predicate in NESTED_SHAPE_PREDICATES:
        yield from shapes.objects(shape, predicate)
    for predicate in SHAPE_LIST_PREDICATES:
        for members in shapes.objects(shape, predicate):
            yield from Collection(shapes, members)


def derive_read_paths(shapes: rdflib.Graph) -> frozenset[ReadPath]:
    header = sparql_prefix_header(shapes)
    found: set[ReadPath] = set()
    for shape in top_level_shapes(shapes):
        found.update(target_read_paths(shapes, shape, header))
        found.update(shape_read_paths(shapes, shape, (), header))
    return frozenset(found)


def reverse_dependency_predicates(read_paths: Iterable[ReadPath]) -> frozenset[URIRef]:
    return frozenset(
        path[0].predicate for path in read_paths if len(path) == 1 and path[0].inverse and path[0].predicate is not None
    )


def step_back(graph: rdflib.Graph, node: Node, step: Step) -> set[Node]:
    if step.inverse:
        return set(graph.objects(node, step.predicate))
    return set(graph.subjects(step.predicate, node))


def step_forward(graph: rdflib.Graph, node: Node, step: Step) -> list[tuple[Node, Node, Node]]:
    if step.inverse:
        return list(graph.triples((None, step.predicate, node)))
    return list(graph.triples((node, step.predicate, None)))


def closure_back(graph: rdflib.Graph, nodes: set[Node], step: Step) -> set[Node]:
    reached = set(nodes)
    frontier = set(nodes)
    while frontier:
        frontier = {before for node in frontier for before in step_back(graph, node, step)} - reached
        reached |= frontier
    return reached


def walk_back(graph: rdflib.Graph, start: Node, prefix: ReadPath) -> set[Node]:
    frontier = {start}
    for step in reversed(prefix):
        if step.closure:
            frontier = closure_back(graph, frontier, step)
        else:
            frontier = {before for node in frontier for before in step_back(graph, node, step)}
        frontier = {node for node in frontier if not isinstance(node, Literal)}
        if not frontier:
            break
    return frontier


class ReadPathIndex:
    def __init__(self, read_paths: Iterable[ReadPath]) -> None:
        self.read_paths = frozenset(read_paths)
        self.by_last_predicate: dict[URIRef | None, list[ReadPath]] = defaultdict(list)
        for path in self.read_paths:
            self.by_last_predicate[path[-1].predicate].append(path)

    @property
    def depth(self) -> int:
        return max(len(path) for path in self.read_paths)

    def matching(self, predicate: Node) -> Iterator[ReadPath]:
        yield from self.by_last_predicate.get(predicate, ())
        yield from self.by_last_predicate.get(None, ())

    def affected_nodes(self, delta: Iterable[tuple[Node, Node, Node]], graph: rdflib.Graph) -> set[Node]:
        affected: set[Node] = set()
        for subject, predicate, value in delta:
            affected.add(subject)
            for path in self.matching(predicate):
                last = path[-1]
                end = value if last.inverse else subject
                if isinstance(end, Literal):
                    continue
                starts = closure_back(graph, {end}, last) if last.closure else {end}
                for start in starts:
                    affected |= walk_back(graph, start, path[:-1])
        return {node for node in affected if isinstance(node, (URIRef, BNode))}
