"""Enforce the versioned MCP inventory in ordinary pytest and coverage CI."""

import ast
import asyncio
import hashlib
import json
import pathlib
import re
import typing as typ

import pytest

from ishiban.api import create_app
from tests.loopback_support import served
from tests.mcp_support import client_at
from tests.storage_support import opened_store

if typ.TYPE_CHECKING:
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
        *(_ROOT / "ishiban").glob("*api.py"),
    ]
    return {
        p.relative_to(_ROOT).as_posix(): int.from_bytes(
            hashlib.sha256(p.read_bytes()).digest()[:8]
        )
        for p in sorted(paths)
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
