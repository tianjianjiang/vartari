import contextlib
import sys
import tempfile

import rdflib

OWL_NOTHING = "http://www.w3.org/2002/07/owl#Nothing"


def merged_graph(paths):
    graph = rdflib.Graph()
    for path in paths:
        graph.parse(path, format="turtle")
    return graph


def run_reasonable(paths):
    import reasonable

    reasoner = reasonable.PyReasoner()
    reasoner.from_graph(merged_graph(paths))
    closure = reasoner.reason()
    nothing_members = [t for t in closure if str(t[2]) == OWL_NOTHING]
    print(
        f"reasonable OWL RL: {len(closure)} triples in closure; owl:Nothing members: {len(nothing_members)}"
    )
    for triple in nothing_members:
        print(f"  {triple[0]}")
    return 0 if not nothing_members else 2


@contextlib.contextmanager
def private_temporary_directory():
    """HermiT's command line scans the folder holding its input file, so that folder must hold nothing else."""
    shared = tempfile.tempdir
    with tempfile.TemporaryDirectory() as private:
        tempfile.tempdir = private
        try:
            yield
        finally:
            tempfile.tempdir = shared


@private_temporary_directory()
def run_hermit(paths):
    import owlready2

    with tempfile.NamedTemporaryFile(suffix=".nt", delete=False) as handle:
        merged_graph(paths).serialize(handle.name, format="nt", encoding="utf-8")
        ntriples_path = handle.name
    world = owlready2.World()
    with open(ntriples_path, "rb") as source:
        ontology = world.get_ontology("https://w3id.org/vartari/ontology").load(
            fileobj=source, format="ntriples"
        )
    try:
        with ontology:
            owlready2.sync_reasoner_hermit(world, infer_property_values=False, debug=0)
    except owlready2.OwlReadyInconsistentOntologyError:
        print("HermiT: INCONSISTENT")
        return 2
    unsatisfiable = [cls.iri for cls in world.inconsistent_classes()]
    print(f"HermiT: consistent; unsatisfiable classes: {unsatisfiable}")
    return 1 if unsatisfiable else 0


if __name__ == "__main__":
    runners = {"reasonable": run_reasonable, "hermit": run_hermit}
    sys.exit(runners[sys.argv[1]](sys.argv[2:]))
