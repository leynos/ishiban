"""Check that absent and invalid GraphQL directory evidence stay distinct."""

import msgspec
import pytest

from ishiban.studio_roadmap_github import decode_documents


def _response(
    object_value: object, errors: list[dict[str, object]] | None = None
) -> bytes:
    """Encode one bounded directory response for the shared decoder.

    Returns
    -------
    bytes
        A response for repository ``a/b``.
    """
    payload: dict[str, object] = {
        "data": {
            "repository": {
                "nameWithOwner": "a/b",
                "object": object_value,
            }
        }
    }
    if errors is not None:
        payload["errors"] = errors
    return msgspec.json.encode(payload)


def test_blob_directory_object_is_an_empty_listing() -> None:
    """A Blob cannot match the directory fragment and has no files."""
    assert not decode_documents(_response({"__typename": "Blob"}), "a/b"), (
        "Treat a non-tree docs entry as empty."
    )


def test_tree_directory_object_requires_entries() -> None:
    """A truncated Tree selection remains an invalid GraphQL response."""
    with pytest.raises(ValueError, match="omitted entries"):
        decode_documents(_response({"__typename": "Tree"}), "a/b")


@pytest.mark.parametrize(
    "identity", [{"__typename": "Tree"}, {}], ids=["tree", "legacy"]
)
def test_tree_directory_object_decodes_its_entries(identity: dict[str, str]) -> None:
    """Both typed trees and entries-only fixtures expose regular files."""
    body = _response({
        **identity,
        "entries": [{"name": "guide.md", "type": "blob", "mode": 0o100644}],
    })
    assert decode_documents(body, "a/b") == ("guide.md",), "Read direct files."


def test_graphql_errors_still_fail_when_the_object_has_no_entries() -> None:
    """The missing-entries default must not hide partial GraphQL failures."""
    body = _response({"__typename": "Blob"}, [{"message": "private detail"}])
    with pytest.raises(ValueError, match="Invalid roadmap response"):
        decode_documents(body, "a/b")
