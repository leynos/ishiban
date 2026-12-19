"""Validate GitHub roadmap object identity and content bounds."""

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban.studio_roadmap_github import decode_head, decode_roadmap
from tests.studio_roadmap_support import head_frame


@pytest.mark.parametrize(
    ("name", "size", "truncated"),
    [("other/name", 2, False), ("a/b", 1, False), ("a/b", 2, True)],
)
def test_invalid_blob(name: str, size: int, *, truncated: bool) -> None:
    """Reject foreign, incomplete or truncated UTF-8 text."""
    blob = {"oid": "abc", "text": "é", "byteSize": size, "isTruncated": truncated}
    repo = {"nameWithOwner": name, "object": blob}
    body = json.dumps({"data": {"repository": repo}}).encode()
    with pytest.raises(ValueError, match="roadmap"):
        decode_roadmap(body, "a/b")


@given(extra=st.integers(min_value=1, max_value=16))
def test_oversized_complete_blob_is_rejected(extra: int) -> None:
    """A complete GitHub blob still cannot exceed the roadmap read bound."""
    markdown = "x" * (1024 * 1024 + extra)
    repo = {
        "nameWithOwner": "a/b",
        "object": {
            "oid": "abc",
            "text": markdown,
            "byteSize": len(markdown),
            "isTruncated": False,
        },
    }
    body = json.dumps({"data": {"repository": repo}}).encode()
    with pytest.raises(ValueError, match="Incomplete roadmap"):
        decode_roadmap(body, "a/b")


@pytest.mark.parametrize("oid", ["HEAD", "1" * 39, "G" * 40, f"{'1' * 40}:x"])
def test_commit_must_be_a_full_object_id(oid: str) -> None:
    """Only a full hexadecimal commit may become part of a blob expression."""
    repo = {"nameWithOwner": "a/b", "object": {"oid": oid}}
    body = json.dumps({"data": {"repository": repo}}).encode()
    with pytest.raises(ValueError, match="commit"):
        decode_head(body, "a/b")


def test_empty_repository_has_no_commit() -> None:
    """A repository without a default-branch commit has no roadmap to read."""
    assert decode_head(head_frame(None).body, "a/b") is None, (
        "An empty repository must not be treated as malformed."
    )
