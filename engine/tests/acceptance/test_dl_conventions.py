import re

import rdflib
from rdflib import OWL, RDF, URIRef
from rdflib.namespace import SKOS

from tests.acceptance.support import OM, ONTOLOGY_FILES
from vartari.ontology import ONTOLOGY_DIR

CONCEPT_NAME = re.compile(r"^[A-Z][A-Za-z0-9]*$")
ROLE_NAME = re.compile(r"^[a-z][A-Za-z0-9]*$")
ROLE_DECLARATIONS = (OWL.ObjectProperty, OWL.DatatypeProperty, OWL.AnnotationProperty, RDF.Property)
SKOS_SCHEMES = {
    OM.dimensions: OM.taskDimension,
    OM.certaintyQualifiers: OM.certainQualifier,
    OM.conditionalityQualifiers: OM.conditionalQualifier,
}


def ontology_graph() -> rdflib.Graph:
    graph = rdflib.Graph()
    for path in sorted(ONTOLOGY_DIR.glob(ONTOLOGY_FILES)):
        graph.parse(path, format="turtle")
    return graph


def local_name(term: URIRef) -> str:
    return str(term)[len(str(OM)) :]


def test_should_keep_dimensions_and_qualifiers_as_skos_concepts() -> None:
    graph = ontology_graph()
    assert {
        scheme: ((scheme, RDF.type, SKOS.ConceptScheme) in graph, (member, SKOS.inScheme, scheme) in graph)
        for scheme, member in SKOS_SCHEMES.items()
    } == {scheme: (True, True) for scheme in SKOS_SCHEMES}


def test_should_name_concepts_capitalised_and_roles_lower_camel_case() -> None:
    graph = ontology_graph()
    concepts = {node for node in graph.subjects(RDF.type, OWL.Class) if str(node).startswith(str(OM))}
    roles = {
        node for kind in ROLE_DECLARATIONS for node in graph.subjects(RDF.type, kind) if str(node).startswith(str(OM))
    }
    assert OM.Disagreement in concepts and OM.dialogueAct in roles
    assert sorted(local_name(node) for node in concepts if not CONCEPT_NAME.match(local_name(node))) == []
    assert sorted(local_name(node) for node in roles if not ROLE_NAME.match(local_name(node))) == []
