"""Verify bounded Lody workspace catalogue readers, framing, and cache sync."""

import json
import sys
import typing as typ

import pytest
from studio_support import stub_lody_catalogues

from ishiban.protocol import ProtocolError
from ishiban.storage.remote_cache import RemoteCacheStore
from ishiban.storage.remote_cache_lody import read_cached_lody_catalogues
from ishiban.studio_lody import (
    StudioLodyReader,
    decode_agent_configs,
    decode_agent_roles,
    decode_github_repositories,
    decode_machines,
    decode_mcp_servers,
    decode_projects,
)

if typ.TYPE_CHECKING:
    import pathlib

    from cmd_mox import CmdMox


def _write_child_script(path: pathlib.Path, script: str) -> pathlib.Path:
    """Create one executable Python child script for transport framing tests.

    Returns
    -------
    pathlib.Path
        Executable script path.
    """
    path.write_text(f"#!{sys.executable}\n{script}", encoding="utf-8")
    path.chmod(0o700)
    return path


def test_decoders_accept_live_envelopes_and_reject_foreign_workspace() -> None:
    """VER-005: All six Lody list decoders validate ok and workspaceId."""
    ws = "ws-1"
    repos = decode_github_repositories(
        json.dumps({
            "ok": True,
            "workspaceId": ws,
            "repositories": [
                {
                    "id": 1,
                    "name": "ishiban",
                    "fullName": "Leynos/Ishiban",
                    "private": False,
                }
            ],
        }).encode(),
        expected_workspace_id=ws,
    )
    assert repos[0].full_name == "leynos/ishiban", (
        "Repository names normalize lowercase."
    )

    machines = decode_machines(
        json.dumps({
            "ok": True,
            "workspaceId": ws,
            "items": [
                {
                    "id": "m1",
                    "name": "box-1",
                    "onlineStatus": "online",
                    "canUse": True,
                    "availability": {"status": "available"},
                    "protocolCapabilities": {"acp": True},
                    "quota": [{"provider": "anthropic", "usedPercent": 12}],
                }
            ],
        }).encode(),
        expected_workspace_id=ws,
    )
    assert machines[0].can_use is True, "Machine availability flag must decode."

    configs = decode_agent_configs(
        json.dumps({
            "ok": True,
            "workspaceId": ws,
            "items": [
                {
                    "id": "c1",
                    "name": "Claude",
                    "machineId": "m1",
                    "cliType": "claude",
                    "agentType": "coding",
                    "runConfig": {"model": "opus"},
                    "availability": {"status": "available"},
                    "capabilityStatus": "ready",
                }
            ],
        }).encode(),
        expected_workspace_id=ws,
    )
    assert configs[0].cli_type == "claude", "Agent config CLI type must decode."

    roles = decode_agent_roles(
        json.dumps({
            "ok": True,
            "workspaceId": ws,
            "items": [
                {
                    "id": "r1",
                    "name": "implementer",
                    "description": "Ships code",
                    "machineId": "m1",
                    "machineCount": 1,
                    "agentConfigId": "c1",
                    "visibility": "workspace",
                    "revision": 3,
                    "runConfig": {},
                    "availability": {},
                }
            ],
        }).encode(),
        expected_workspace_id=ws,
    )
    assert roles[0].revision == 3, "Agent role revision must decode."

    projects = decode_projects(
        json.dumps({
            "ok": True,
            "workspaceId": ws,
            "items": [
                {
                    "id": "p1",
                    "name": "ishiban",
                    "kind": "local",
                    "repoFullName": "leynos/ishiban",
                    "machineId": "m1",
                    "localPath": "/srv/ishiban",
                }
            ],
        }).encode(),
        expected_workspace_id=ws,
    )
    assert projects[0].kind == "local", "Local project kind must be preserved."

    servers = decode_mcp_servers(
        json.dumps({
            "ok": True,
            "workspaceId": ws,
            "items": [{"id": "s1", "name": "firecrawl"}],
        }).encode(),
        expected_workspace_id=ws,
    )
    assert servers[0].name == "firecrawl", "MCP server name must decode."

    with pytest.raises(ProtocolError):
        decode_github_repositories(
            json.dumps({
                "ok": True,
                "workspaceId": "other",
                "repositories": [],
            }).encode(),
            expected_workspace_id=ws,
        )


@pytest.mark.asyncio
async def test_lody_reader_skips_chunked_transport_chatter_and_rejects_garbage(
    tmp_path: pathlib.Path,
) -> None:
    """GAP-003/VER-005: Chunked Remote Streams chatter skips cleanly; garbage fails."""
    good_cli = _write_child_script(
        tmp_path / "good_lody",
        """
import sys, time
sys.stdout.write("[ws-1] Remote Streams")
sys.stdout.flush()
time.sleep(0.02)
sys.stdout.write(" transport attached\\n")
sys.stdout.write('{"ok":true,"workspaceId":"ws-1","items":[{"id":"m1","name":"box","onlineStatus":"online","canUse":true,"availability":{},"protocolCapabilities":{},"quota":[]}]}')
sys.stdout.write("\\n[ws-1] Remote Streams transport detached\\n")
sys.stdout.flush()
time.sleep(10)
""",
    )
    reader = StudioLodyReader(executable=str(good_cli))
    machines = await reader.list_machines("ws-1", "leynos")
    assert len(machines) == 1, "Reader must decode framed JSON without waiting for EOF."

    bad_cli = _write_child_script(
        tmp_path / "bad_lody",
        """
import sys
sys.stdout.write("unrecognized warning line\\n{}\\n")
sys.stdout.flush()
""",
    )
    bad_reader = StudioLodyReader(executable=str(bad_cli))
    with pytest.raises(ProtocolError):
        await bad_reader.list_machines("ws-1", "leynos")


@pytest.mark.asyncio
async def test_sync_dispatch_catalogues_persists_and_retains_cache_on_error(
    tmp_path: pathlib.Path,
    cmd_mox: CmdMox,
) -> None:
    """Successful sync caches all five catalogues; later failure retains warm rows."""
    ws = "ws-1"
    stub_lody_catalogues(cmd_mox)
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        reader = StudioLodyReader()
        outcome = await reader.sync_dispatch_catalogues(cache, ws, "leynos")
        assert outcome.error_category is None, "Clean sync must record no error."
        cached = await read_cached_lody_catalogues(cache, ws)
        assert len(cached["machines"]) == 1, "Machines must be persisted in cache."

        failing_reader = StudioLodyReader(executable="/nonexistent/lody-binary")
        failed = await failing_reader.sync_dispatch_catalogues(cache, ws, "leynos")
        assert failed.error_category == "cli", "Missing CLI must map to category=cli."
        retained = await read_cached_lody_catalogues(cache, ws)
        assert len(retained["machines"]) == 1, (
            "Upstream failure must retain previously cached workspace catalogues."
        )
    finally:
        await cache.close()


def test_missing_catalogue_cannot_replace_warm_rows() -> None:
    """Missing lists indicate a broken response, unlike an explicit empty list."""
    incomplete = b'{"ok":true,"workspaceId":"ws-1"}'
    with pytest.raises(ProtocolError):
        decode_machines(incomplete, expected_workspace_id="ws-1")
    with pytest.raises(ProtocolError):
        decode_github_repositories(incomplete, expected_workspace_id="ws-1")
