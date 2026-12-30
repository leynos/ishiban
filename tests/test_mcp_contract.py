"""Enforce the versioned MCP inventory in ordinary pytest and coverage CI."""

import ast
import asyncio
import hashlib
import json
import pathlib
import re
import typing as typ

import pytest

from ishiban import public_projection
from ishiban.api import create_app
from tests.loopback_support import served
from tests.mcp_board_support import board_clients
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
    import httpx2
    from mcp import ClientSession
    from syrupy.assertion import SnapshotAssertion

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_MATRIX = _ROOT / "docs/mcp-capabilities.md"


def _routes() -> set[str]:
    """Discover every registered route, failing closed on computed paths.

    Returns
    -------
    set
        Public HTTP paths independently of the matrix.
    """
    routes = set()
    for source in (_ROOT / "ishiban").rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_bytes())):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", None) == "add_route"
            ):
                routes.add(ast.literal_eval(node.args[0]))
    return routes


def _inventory() -> tuple[set[str], set[str]]:
    """Require each documented operation to identify a parity test.

    Returns
    -------
    tuple
        HTTP routes and tool names from the versioned table.
    """
    routes: set[str] = set()
    names: set[str] = set()
    for line in _MATRIX.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or "test_mcp_" not in line:
            continue
        _, feature, paths, tools, scope, test, _ = line.split("|")
        assert feature.strip(), "Name each capability."
        assert scope.strip(), "Document the visibility and operation scope."
        routes.update(re.findall(r"`(/[^`]+)`", paths))
        mapped = re.findall(r"`([\w.]+)`", tools)
        assert mapped, "List a tool for each supported operation."
        assert names.isdisjoint(mapped), "Map every tool to a single capability."
        names.update(mapped)
        source = (_ROOT / "tests" / test.strip()).read_text(encoding="utf-8")
        assert "def test_" in source, "Reference an executable parity test."
        assert all(name in source for name in mapped), test
    return routes, names


def _fingerprints() -> dict[str, int]:
    """Track public surface changes including browser-only operator actions.

    Returns
    -------
    dict
        Short source digests identify changed files in the review diff.
        These labels serve change detection only.
    """
    paths = [
        *(_ROOT / "src").rglob("*.ts"),
        *(_ROOT / "src").rglob("*.tsx"),
        *(_ROOT / "ishiban").rglob("*.py"),
    ]
    return {
        p.relative_to(_ROOT).as_posix(): int.from_bytes(
            hashlib.sha256(p.read_bytes()).digest()[:8]
        )
        for p in sorted(set(paths))
    }


def test_entries_match(snapshot: SnapshotAssertion) -> None:
    """A new route or a changed UI action needs an inventory review."""
    paths, _ = _inventory()
    assert paths == _routes(), "Update the matrix when routes change."
    assert _fingerprints() == snapshot, (
        "Review MCP parity for the changed source files."
    )


@pytest.mark.asyncio
async def test_discovered_contract(
    tmp_path: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Verify every operation over HTTP, including rejection of unknown input."""
    _, names = _inventory()
    async with (
        opened_store(tmp_path) as store,
        served(create_app(store).with_mcp()) as origin,
        client_at(origin, asyncio.Event()) as client,
    ):
        tools = (await client.list_tools()).tools
        assert sorted(t.name for t in tools) == sorted(names), (
            "Discovery must match the documented inventory."
        )
        contracts = {}
        for tool in tools:
            assert tool.annotations, "Declare the write classification."
            contracts[tool.name] = (
                tool.annotations.readOnlyHint,
                json.dumps(tool.inputSchema, sort_keys=True),
            )
            rejected = await client.call_tool(tool.name, {"unrecognizedField": True})
            assert rejected.isError, tool.name
        assert contracts == snapshot, (
            "Review changed tool schemas and write permissions."
        )


def test_projection_in_inventory() -> None:
    """A changed shared projection must invalidate the capability inventory."""
    assert "ishiban/public_projection.py" in _fingerprints(), (
        "Include the shared session projection in the parity gate."
    )


def _shape(value: object) -> object:
    """Keep wire field names and types while discarding dynamic sample values.

    Returns
    -------
    object
        For example, a changing journal cursor becomes the label ``integer``.
    """
    match value:
        case dict():
            return {key: _shape(item) for key, item in value.items()}
        case list():
            return [_shape(item) for item in value]
        case _:
            labels = {bool: "boolean", int: "integer", float: "number", str: "string"}
            return "null" if value is None else labels[type(value)]


async def _board_response(client: ClientSession, web: httpx2.AsyncClient) -> object:
    """Compare both wire representations before checking the reviewed contract.

    Returns
    -------
    object
        The shape of the shared board and one public session.
    """
    result = await client.call_tool("board_snapshot", {})
    assert result.structuredContent, result.content
    browser = (await web.get("/api/v1/snapshot")).json()
    assert browser == result.structuredContent, "Publish the same session fields."
    assert len(browser["sessions"]) == 1, "Exercise a populated public projection."
    return _shape(browser)


def _check_response(shape: object) -> None:
    """Require explicit review even when both adapters change in lockstep."""
    path = _ROOT / "docs/mcp-board-response-v1.json"
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert shape == expected, "Review the shared board response contract."


@pytest.mark.asyncio
async def test_shared_response_change(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject an unmapped field even when both adapters pass it through."""
    original = public_projection.public_session

    def changed(row: dict[str, object]) -> dict[str, object]:
        """Model a new public capability in the shared projection.

        Returns
        -------
        dict
            The original projection with one unreviewed field.
        """
        return {**original(row), "newOperatorAction": True}

    async with board_clients(tmp_path) as (client, web):
        _check_response(await _board_response(client, web))
        monkeypatch.setattr(public_projection, "public_session", changed)
        altered = await _board_response(client, web)
        with pytest.raises(AssertionError, match="shared board response"):
            _check_response(altered)


def test_studio_response_change_invalidates_inventory(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detect a new shared field without changing either Studio adapter."""
    relative = "ishiban/studio_service.py"
    original = (_ROOT / relative).read_text(encoding="utf-8")
    service = tmp_path / relative
    service.parent.mkdir()
    service.write_text(original, encoding="utf-8")
    monkeypatch.setitem(globals(), "_ROOT", tmp_path)
    baseline = _fingerprints()
    changed = original.replace(
        '"repositories": rows}', '"repositories": rows, "newField": True}', 1
    )
    assert changed != original, "Locate the shared repository response."
    service.write_text(changed, encoding="utf-8")
    assert _fingerprints() != baseline, "Require review of shared service changes."
