import uuid

from vartari.ontology import ontology_hash

ONTOLOGY_SHA256 = ontology_hash()
TEST_IRI_PREFIX = "urn:vartari-test:"


def opaque_iri(name: str) -> str:
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, TEST_IRI_PREFIX + name)}"


UNIT_IRI = opaque_iri("unit-1")
ANNOTATION_IRI = opaque_iri("annotation-1")
CONFIRMATION_IRI = opaque_iri("confirmation-1")
USER_IRI = f"{TEST_IRI_PREFIX}user-1"
ANNOTATION_BYTES = f"<{ANNOTATION_IRI}> <urn:vartari-test:ofUnit> <{UNIT_IRI}> .\n".encode()
ASSERTION_IRI = opaque_iri("assertion-1")
SKOLEM_CHILD_IRI = f"{ASSERTION_IRI}/.well-known/genid/n0"
SKOLEM_NEEDLE = "zqxskolemneedle7731"
SKOLEM_ASSERTION_BYTES = (
    f"<{ASSERTION_IRI}> <urn:vartari-test:hasName> <{SKOLEM_CHILD_IRI}> .\n"
    f'<{SKOLEM_CHILD_IRI}> <urn:vartari-test:label> "{SKOLEM_NEEDLE}" .\n'
).encode()
