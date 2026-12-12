"""Check that partial GitHub responses cannot become task prompts."""

import json
import typing as typ

import pytest

from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.studio_roadmap import Roadmaps, decode_roadmap

if typ.TYPE_CHECKING:
    from pathlib import Path

    from cmd_mox import CmdMox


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


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ['{"format_version":1,"phases":[]}', "invalid"])
async def test_export_fallback(tmp_path: Path, cmd_mox: CmdMox, payload: str) -> None:
    """An incompatible exporter leaves neither a canonical view nor a source file."""
    cmd_mox.stub("mapsplice").returns(stdout=payload)
    reader = Roadmaps("w1", RemoteCacheStore(tmp_path))
    assert await reader.export_markdown("# Example") is None, "Fall back to Markdown."
    assert not list((tmp_path / "tmp").iterdir()), "Remove the temporary source."
