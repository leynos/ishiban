"""Exercise reservation outcomes, redacted diagnostics and owner comparisons."""

import hashlib
import logging
import typing as typ

import pytest
from storage_support import opened_store

from ishiban import diagnostics, session_registry
from ishiban.session_registry import LEGACY_PROVIDER, ExternalSessionRef
from ishiban.storage import session_registry as registry
from ishiban.storage.enrichment_commit import enrichment_refusal
from ishiban.storage.models import session_bindings

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_reservation_outcomes_are_explicit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """SQL reports each attempt to its caller without leaking diagnostics."""
    ref = ExternalSessionRef(LEGACY_PROVIDER, "w1", "reserved-id")
    async with opened_store(tmp_path) as store, store._engine.begin() as connection:
        with caplog.at_level(logging.WARNING):
            first = await registry.reserve_session(connection, "w1", ref)
            replay = await registry.reserve_session(connection, "w1", ref)
            assert first.session_id == replay.session_id == ref.external_id, (
                "Replay must recover the same public ID."
            )
            assert (first.outcome, replay.outcome) == ("reserved", "replayed"), (
                "Expose reservation and replay to the transaction owner."
            )
            with pytest.raises(session_registry.SessionIdentityConflictError):
                await registry.reserve_session(
                    connection,
                    "w1",
                    ExternalSessionRef("peer", "remote", "secret"),
                    new_session_id=lambda: ref.external_id,
                )
        assert "identity_conflict" not in caplog.text, "Only the command logs."


@pytest.mark.asyncio
async def test_discovery_logs_only_redacted_conflict_tags(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A collision on a late parent identifies that parent without disclosing IDs."""
    ref = ExternalSessionRef("provider-private", "workspace-private", "private-child")
    parent = "secret-parent\noperation=injected"
    async with opened_store(tmp_path) as store:
        choices = iter(("child-public", "taken"))
        command = registry.StoredSessionRegistry(
            store.workspace_id, store._engine, store._write_lock, choices.__next__
        )
        await command.bind(ExternalSessionRef(LEGACY_PROVIDER, "w1", "taken"))
        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(
                session_registry.SessionIdentityConflictError, match="identity_conflict"
            ) as collision,
        ):
            await command.bind(ref, parent_external_id=parent)
        assert await command.owner("child-public") is None, "Roll back the family."
        assert parent not in str(collision.value), "Keep exception text safe."
        values = ("w1", ref.provider_instance, ref.upstream_workspace, parent)
        tags = [hashlib.sha256(value.encode()).hexdigest()[:16] for value in values]
        diagnostics.get_logger("root").flush_handlers()
        warnings = [
            row.getMessage()
            for row in caplog.records
            if row.name == diagnostics.COLLECTOR
        ]
        assert len(warnings) == 1, "Report the failed family once."
        expected = (
            "operation=session_binding.reserve category=identity_conflict "
            f"workspace_tag={tags[0]} provider_tag={tags[1]} "
            f"upstream_workspace_tag={tags[2]} external_tag={tags[3]}"
        )
        assert warnings[0] == expected, "Expose only fixed fields and opaque tags."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner", "allowed"),
    [
        (ExternalSessionRef(LEGACY_PROVIDER, "w1", "public"), True),
        (ExternalSessionRef(LEGACY_PROVIDER, "different", "public"), False),
        (ExternalSessionRef("retired", "w1", "public"), False),
        (ExternalSessionRef(LEGACY_PROVIDER, "w1", "different"), False),
    ],
)
async def test_read_and_commit_share_legacy_policy(
    tmp_path: Path, owner: ExternalSessionRef, *, allowed: bool
) -> None:
    """The transaction must reject exactly the owners declined before lookup."""
    async with opened_store(tmp_path) as store:
        generation = await store.begin_generation()
        async with store._engine.begin() as connection:
            # Permit a mismatched legacy ID that discovery would never allocate.
            await connection.execute(
                session_bindings.insert().values(
                    workspace_id="w1",
                    session_id="public",
                    provider_instance=owner.provider_instance,
                    upstream_workspace=owner.upstream_workspace,
                    external_id=owner.external_id,
                )
            )
            refusal = await enrichment_refusal(
                connection, store.enrichment, generation, "public"
            )
        accepted = await session_registry.belongs_to_legacy(
            store.registry.owner, "w1", "public"
        )
        assert accepted is allowed, "Guard lookups by the complete owner."
        assert (refusal is None) is allowed, (
            "Repeat the exact ownership check at commit."
        )
