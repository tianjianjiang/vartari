import rdflib
from rdflib import RDF, XSD, BNode, Literal, Namespace, URIRef

from vartari.kernel.tbox import OM
from vartari.store.chain import Verdict

PROV = Namespace("http://www.w3.org/ns/prov#")
OUTCOME_BY_VERDICT = {
    Verdict.ACCEPTED: OM.passed,
    Verdict.REJECTED: OM.failed,
    Verdict.TIMEOUT: OM.timedOut,
    Verdict.DEFERRED: OM.timedOut,
}
ONTOLOGY_HASH_PREFIX = "sha256:"


def ntriples(graph: rdflib.Graph) -> bytes:
    text = graph.serialize(format="nt", encoding="utf-8").decode("utf-8")
    return "".join(f"{line}\n" for line in sorted(line for line in text.splitlines() if line.strip())).encode("utf-8")


def kernel_record(graph: rdflib.Graph, node: URIRef, kind: URIRef, ontology_sha256: str, at: str) -> None:
    activity = BNode()
    graph.add((node, RDF.type, kind))
    graph.add((node, OM.checkedAgainst, Literal(ONTOLOGY_HASH_PREFIX + ontology_sha256)))
    graph.add((node, OM.channel, OM.kernelChannel))
    graph.add((node, OM.ingestionTime, Literal(at, datatype=XSD.dateTime)))
    graph.add((node, PROV.wasGeneratedBy, activity))
    graph.add((activity, RDF.type, OM.KernelCheck))


def check_result_body(
    check_iri: str,
    record_iri: str,
    verdict: Verdict,
    ontology_sha256: str,
    at: str,
    level: int | None = None,
    raw_sha256: str | None = None,
) -> bytes:
    graph = rdflib.Graph()
    node = URIRef(check_iri)
    kernel_record(graph, node, OM.CheckResult, ontology_sha256, at)
    graph.add((node, OM.checkedRecord, URIRef(record_iri)))
    graph.add((node, OM.checkOutcome, OUTCOME_BY_VERDICT[verdict]))
    if verdict is Verdict.REJECTED and level is not None:
        graph.add((node, OM.contradictionLevel, Literal(level, datatype=XSD.integer)))
    if raw_sha256 is not None:
        graph.add((URIRef(record_iri), OM.contentAddress, Literal(f"sha256:{raw_sha256}")))
    return ntriples(graph)


def suspected_fill_in_body(
    fill_in_iri: str, record_iri: str, values: list[str], ontology_sha256: str, at: str
) -> bytes:
    graph = rdflib.Graph()
    node = URIRef(fill_in_iri)
    kernel_record(graph, node, OM.SuspectedFillIn, ontology_sha256, at)
    graph.add((node, OM.flaggedRecord, URIRef(record_iri)))
    for value in values:
        graph.add((node, OM.flaggedValue, Literal(value)))
    return ntriples(graph)
