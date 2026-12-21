"""Check public provider identity on the snapshot and event stream.

Use the committed event cursor to pair wire projections independently of
session order, public ID allocation and the number of lifecycle events.
"""

import contextlib
import hashlib
import typing as typ

import msgspec
import pytest
import storage_support as support
from board_replay_support import replay_events
from falcon import testing
from test_source_replay import _snapshot

from ishiban.api import create_app
from ishiban.api_readers import ApiReaders
from ishiban.board_presentation import BoardPresentation
from ishiban.board_queries import BoardQueries
from ishiban.lody_links import is_native_linkable
from ishiban.public_projection import public_provider_name, public_session
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_source_aliases_hide_private_names_on_both_wires(tmp_path: Path) -> None:
    """Public flags distinguish primary sessions from opaque provider aliases."""
    peers = ("private-host", "other-host")
    async with support.opened_store(tmp_path) as store:
        cursors: dict[str, int] = {}
        frames = {}
        for provider in (LEGACY_PROVIDER, *peers):
            journal = store.journal(provider)
            cursor = await journal.ingest(
                _snapshot(1), await journal.begin_generation()
            )
            cursors[provider] = cursor
            async with contextlib.aclosing(
                replay_events(store).tail(cursor - 1)
            ) as stream:
                frames[cursor] = await anext(stream)
        async with testing.ASGIConductor(create_app(store)) as api:
            response = await api.simulate_get("/api/v1/snapshot")
        rows = {row["lastEventId"]: row for row in response.json["sessions"]}
        stream_bytes = b"".join(frame.serialize() for frame in frames.values())
        for peer in peers:
            assert peer.encode() not in response.content, "Redact the entire snapshot."
            assert peer.encode() not in stream_bytes, "Redact every SSE frame."
        for cursor, frame in frames.items():
            assert rows[cursor]["isPrimarySource"] is (
                cursor == cursors[LEGACY_PROVIDER]
            ), "Only primary evidence can use the workspace generation."
            payload = msgspec.convert(frame.json, type=dict[str, object])
            assert payload["projection"] == rows[cursor], "Replay the same public row."
        assert rows[cursors[LEGACY_PROVIDER]]["providerInstance"] == "lody-default", (
            "Identify the legacy provider on every public board projection."
        )
        aliases = [rows[cursors[peer]]["providerInstance"] for peer in peers]
        assert len(set(aliases)) == len(peers), "Do not collapse independent sources."
        for name, alias in zip(peers, aliases, strict=True):
            expected = "source:" + hashlib.sha256(name.encode()).hexdigest()
            assert alias == public_provider_name(name) == expected, (
                "Expose only the full stable digest of the provider name."
            )


@pytest.mark.parametrize("instance", ["other", "", None])
def test_explicit_foreign_identity_cannot_claim_primary(instance: str | None) -> None:
    """Recompute the public flag even for inconsistent stored metadata."""
    row = public_session({"providerInstance": instance, "isPrimarySource": True})
    assert row["isPrimarySource"] is False, "Only an absent owner implies legacy."


@pytest.mark.asyncio
async def test_board_owner_overrides_missing_projection_metadata(
    tmp_path: Path,
) -> None:
    """Unbound or secondary rows must not inherit the primary generation."""
    async with support.opened_store(tmp_path) as store:
        peer = await store.registry.bind(ExternalSessionRef("peer", "remote", "s1"))
        board = BoardPresentation(
            BoardQueries(
                store.workspace_id, store.registry, ApiReaders(), is_native_linkable
            )
        )
        rows = await board.sessions([
            {"sessionId": peer.session_id},
            {"sessionId": "unbound"},
        ])
        assert [row["isPrimarySource"] for row in rows] == [False, False], (
            "Require registry ownership."
        )
