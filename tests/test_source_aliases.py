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
from falcon import testing
from test_source_replay import _snapshot

from ishiban.api import EventsResource, create_app
from ishiban.public_projection import public_provider_name
from ishiban.session_registry import LEGACY_PROVIDER

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_source_aliases_hide_private_names_on_both_wires(tmp_path: Path) -> None:
    """Peers have distinct SHA-256 labels and legacy rows keep their wire shape."""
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
                EventsResource(store).tail(cursor - 1)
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
            payload = msgspec.convert(frame.json, type=dict[str, object])
            assert payload["projection"] == rows[cursor], "Replay the same public row."
        assert "providerInstance" not in rows[cursors[LEGACY_PROVIDER]], (
            "Existing clients receive the original legacy shape."
        )
        aliases = [rows[cursors[peer]]["providerInstance"] for peer in peers]
        assert len(set(aliases)) == len(peers), "Do not collapse independent sources."
        for name, alias in zip(peers, aliases, strict=True):
            expected = "source:" + hashlib.sha256(name.encode()).hexdigest()
            assert alias == public_provider_name(name) == expected, (
                "Expose only the full stable digest of the provider name."
            )
