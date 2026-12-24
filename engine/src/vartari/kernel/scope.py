"""Check-scope extraction (plan Architecture item 4, hypothesis measured in M1).

Depth rule: from every affected node the scope follows each read path derived from shapes.ttl
(property paths, nested shapes, sh:class type reads, sh:closed outgoing edges, the SPARQL
constraint and target patterns, and their inverse patterns) step by step, so the depth is the
longest derived read path (ReadPathIndex.depth) and closure steps are followed to a fixpoint.
On top of that the scope adds the rdf:type triples of every node it reached, the full outgoing
closure of every blank node it reached, and the whole TBox.
"""

from collections.abc import Iterable

import rdflib
from rdflib import RDF, BNode, Literal
from rdflib.term import Node

from vartari.kernel.read_paths import ReadPath, ReadPathIndex, Step, step_forward

ReadTrie = dict[Step, "ReadTrie"]


def build_trie(read_paths: Iterable[ReadPath]) -> ReadTrie:
    root: ReadTrie = {}
    for path in read_paths:
        level = root
        for step in path:
            level = level.setdefault(step, {})
    return root


def next_node(triple: tuple[Node, Node, Node], step: Step) -> Node:
    return triple[0] if step.inverse else triple[2]


def walk_read_paths(
    store_graph: rdflib.Graph, affected: Iterable[Node], trie: ReadTrie, scope: rdflib.Graph
) -> set[Node]:
    reached: set[Node] = set()
    visited: set[tuple[Node, int]] = set()
    repeat_levels: dict[tuple[Step, int], ReadTrie] = {}
    stack = [(node, trie) for node in affected]
    while stack:
        node, level = stack.pop()
        key = (node, id(level))
        if key in visited or isinstance(node, Literal):
            continue
        visited.add(key)
        reached.add(node)
        for step, children in level.items():
            if step.closure:
                stack.append((node, children))
            for triple in step_forward(store_graph, node, step):
                scope.add(triple)
                following = next_node(triple, step)
                stack.append((following, children))
                if step.closure:
                    repeat = repeat_levels.setdefault((step, id(children)), {step: children})
                    stack.append((following, repeat))
    return reached


def add_types_and_blank_closure(store_graph: rdflib.Graph, scope: rdflib.Graph, nodes: set[Node]) -> None:
    pending = [node for node in nodes if isinstance(node, BNode)]
    for node in nodes:
        for triple in store_graph.triples((node, RDF.type, None)):
            scope.add(triple)
    for subject, _, value in list(scope):
        if isinstance(subject, BNode):
            pending.append(subject)
        if isinstance(value, BNode):
            pending.append(value)
    closed: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in closed:
            continue
        closed.add(node)
        for triple in store_graph.triples((node, None, None)):
            scope.add(triple)
            if isinstance(triple[2], BNode):
                pending.append(triple[2])


class ScopeExtractor:
    def __init__(self, read_paths: ReadPathIndex, tbox: rdflib.Graph) -> None:
        self.read_paths = read_paths
        self.trie = build_trie(read_paths.read_paths)
        self.tbox = tbox

    @property
    def depth(self) -> int:
        return self.read_paths.depth

    def extract(self, store_graph: rdflib.Graph, affected: Iterable[Node]) -> rdflib.Graph:
        scope = rdflib.Graph()
        scope += self.tbox
        reached = walk_read_paths(store_graph, affected, self.trie, scope)
        add_types_and_blank_closure(store_graph, scope, reached)
        return scope


def extract_scope(
    store_graph: rdflib.Graph, affected: Iterable[Node], tbox: rdflib.Graph, read_paths: ReadPathIndex
) -> rdflib.Graph:
    return ScopeExtractor(read_paths, tbox).extract(store_graph, affected)
