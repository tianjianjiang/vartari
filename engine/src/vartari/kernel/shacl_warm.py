from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

import pyshacl
import rdflib
from pyshacl.functions import gather_functions
from pyshacl.graph_abstraction import DataGraph
from pyshacl.rules import gather_rules
from pyshacl.target import apply_target_types, gather_target_types
from pyshacl.validator import Validator
from rdflib import BNode, URIRef
from rdflib.namespace import SH
from rdflib.term import Node

from vartari.kernel.read_paths import ReadPathIndex, derive_read_paths, reverse_dependency_predicates
from vartari.ontology import SHAPES_PATH

GATE_OPTIONS = {"inference": "none", "advanced": True, "inplace": True}
Triple = tuple[Node, Node, Node]
ResultKey = tuple[Node, Node, Node, Node | None]


@dataclass(frozen=True)
class GateResult:
    conforms: bool
    report: rdflib.Graph
    validated_focus_nodes: int
    timed_out: bool = False


def load_shapes(path: Path = SHAPES_PATH) -> rdflib.Graph:
    return rdflib.Graph().parse(path, format="turtle")


def result_keys(report: rdflib.Graph) -> set[ResultKey]:
    return {
        (
            report.value(result, SH.focusNode),
            report.value(result, SH.sourceShape),
            report.value(result, SH.sourceConstraintComponent),
            report.value(result, SH.resultPath),
        )
        for result in report.objects(None, SH.result)
    }


def result_count(report: rdflib.Graph) -> int:
    return sum(1 for _ in report.objects(None, SH.result))


def flagged_focus_nodes(report: rdflib.Graph) -> set[Node]:
    return {focus for focus, *_ in result_keys(report)}


def full_validation(data: rdflib.Graph, shapes: rdflib.Graph, *, inplace: bool) -> tuple[bool, rdflib.Graph]:
    conforms, report, _ = pyshacl.validate(data, shacl_graph=shapes, inference="none", advanced=True, inplace=inplace)
    return bool(conforms), report


def focus_only_validation(
    data: rdflib.Graph, shapes: rdflib.Graph, focus: Iterable[URIRef]
) -> tuple[bool, rdflib.Graph]:
    conforms, report, _ = pyshacl.validate(
        data,
        shacl_graph=shapes,
        inference="none",
        advanced=True,
        inplace=True,
        focus_nodes=sorted(str(node) for node in focus),
    )
    return bool(conforms), report


def has_targets(shape: object) -> bool:
    return any(len(list(targets)) > 0 for targets in shape.target()) or bool(shape.advanced_target())


class WarmShaclGate:
    def __init__(self, shapes: rdflib.Graph, data: rdflib.Graph) -> None:
        self.shapes = shapes
        self.data = data
        self.data_graph = DataGraph.from_rdflib(data)
        self.validator = Validator(self.data_graph, shacl_graph=shapes, options=dict(GATE_OPTIONS))
        self.executor = self.validator.make_executor()
        self.executor.focus_nodes = None
        shapes_graph = self.validator.shacl_graph
        all_shapes = shapes_graph.shapes
        if gather_functions(self.executor, shapes_graph) or gather_rules(self.executor, shapes_graph):
            raise ValueError("the warm gate does not apply SHACL-AF functions or rules")
        for shape in all_shapes:
            shape.set_advanced(True)
        apply_target_types(gather_target_types(shapes_graph))
        self.top_shapes = [shape for shape in all_shapes if has_targets(shape)]
        self.read_paths = ReadPathIndex(derive_read_paths(shapes))

    @property
    def reverse_dependency_predicates(self) -> frozenset[URIRef]:
        return reverse_dependency_predicates(self.read_paths.read_paths)

    def affected_nodes(self, delta_triples: Iterable[Triple], graph: rdflib.Graph | None = None) -> set[Node]:
        return self.read_paths.affected_nodes(delta_triples, self.data if graph is None else graph)

    def check(
        self,
        focus: Collection[Node],
        data: rdflib.Graph | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> GateResult:
        target = self.data_graph if data is None else DataGraph.from_rdflib(data)
        wanted = {node for node in focus if isinstance(node, (URIRef, BNode))}
        conforms = True
        reports: list[tuple] = []
        validated = 0
        timed_out = False
        for shape in self.top_shapes:
            targeted = [node for node in shape.focus_nodes(target) if node in wanted]
            if not targeted:
                continue
            if should_stop is not None and should_stop():
                timed_out = True
                break
            validated += len(targeted)
            shape_conforms, shape_reports = shape.validate(self.executor, target, focus=targeted)
            conforms = conforms and shape_conforms
            reports.extend(shape_reports)
        report, _ = Validator.create_validation_report(self.validator.shacl_graph, conforms, reports)
        return GateResult(conforms=conforms, report=report, validated_focus_nodes=validated, timed_out=timed_out)
