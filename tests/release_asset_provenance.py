"""Small fixtures for release-asset provenance tests."""

import hashlib


def sha256_hex(content: bytes) -> str:
    """Return the SHA-256 hex digest of test bytes.

    Returns
    -------
    str
        The resolved string.
    """
    return hashlib.sha256(content).hexdigest()


def provenance_record(name: str, digest: str) -> list[dict[str, object]]:
    """Build a verifier result with one named digest subject.

    Returns
    -------
    list[dict[str, object]]
        The requested values.
    """
    return [
        {
            "verificationResult": {
                "statement": {"subject": [{"name": name, "digest": {"sha256": digest}}]}
            }
        }
    ]
