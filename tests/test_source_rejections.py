"""Verify source rejection diagnostics at the journal command boundary.

The injected sink observes only structured command failures. It must never
receive arbitrary exception text or raw session and workspace identifiers.
"""

import typing as typ

import msgspec
import pytest
import storage_support as support
from test_source_replay import _snapshot

from ishiban.observation_journal import SourceIdentityError, SupersededGenerationError
from ishiban.storage import source_fence
from ishiban.storage.source_fence import SourceFence, SourceRejection, SourceRejections

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ishiban.observation_journal import SourceError, SourceReason


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["stale_generation", "foreign_workspace"])
async def test_rejections_report_bounded_private_diagnostics(
    tmp_path: Path, reason: str
) -> None:
    """A rejection gives operators a stable reason without logging source material."""
    reports: list[SourceRejection] = []
    rejections = SourceRejections(reports.append)
    async with support.opened_store(tmp_path) as store:
        journal = store.journal("private-provider")
        first = await journal.begin_generation()
        await journal.begin_generation()
        event = _snapshot(1)
        error = SupersededGenerationError
        if reason == "foreign_workspace":
            event = msgspec.structs.replace(event, workspace_id="private-workspace")
            error = SourceIdentityError
        before = await store.snapshot()
        for attempt in (1, 2):
            handle = store.journal("private-provider", rejections=rejections)
            with pytest.raises(error) as caught:
                await handle.ingest(event, first, raw=b"private-payload")
            (report,) = reports
            reports.clear()
            assert caught.value.reason == reason, "Expose a typed rejection."
            _check_diagnostic(caught.value, report, attempt)
        assert await store.snapshot() == before, "Rejected workers cannot advance."


def _check_diagnostic(
    failure: SourceError, report: SourceRejection, attempt: int
) -> None:
    """Compare caller-visible fields with the adapter's counted diagnostic."""
    reason = failure.reason
    expected = 2 if reason == "stale_generation" else None
    assert failure.supplied == 1, "Keep the supplied token."
    assert failure.active == expected, "Only report known generations."
    assert failure.args == (reason,), "No storage diagnostics in domain errors."
    assert report.reason == reason, "Report the rejection type."
    assert report.rejected == attempt, "Count once across handles."
    message = str(report)
    assert message == (
        f"operation=source.ingest reason={reason} provider_tag={report.provider_tag} "
        f"workspace_tag={report.workspace_tag} supplied=1 active={expected} "
        f"bucket={report.provider_tag[0]} rejected={attempt}"
    ), "Keep the diagnostic format stable."
    assert "private-" not in message, "Do not log upstream identities."
    assert "w1" not in message, "Do not log the workspace."


def test_unstructured_identity_error_is_not_logged() -> None:
    """Only a validated rejection can supply safe fields for the diagnostic.

    Raises
    ------
    SourceIdentityError
        Raised inside the command and caught by the test.
    """
    reports: list[SourceRejection] = []
    with (
        pytest.raises(SourceIdentityError),
        SourceRejections(reports.append).command(
            SourceFence("w1", "local", "w1"), "ingest"
        ),
    ):
        raise SourceIdentityError(typ.cast("SourceReason", "private"))
    assert not reports, "An arbitrary exception message may contain source data."


def test_missing_stream_rejection_remains_uncounted() -> None:
    """Validation supplies only domain fields outside the command boundary."""
    envelope = msgspec.structs.replace(_snapshot(1), stream_id="")
    fence = SourceFence("w1", "peer", envelope.workspace_id)
    with pytest.raises(SourceIdentityError) as caught:
        fence.validate_envelope(envelope, 7)
    failure = caught.value
    assert (failure.reason, failure.supplied, failure.active) == (
        "missing_identity",
        7,
        None,
    ), "Preserve the supplied generation without inventing an active one."
    assert failure.args == ("missing_identity",), "Only commands construct diagnostics."


def test_command_rejection_count_saturates() -> None:
    """Keep reporting the last representable count after a bucket fills."""
    limit = source_fence.MAX_REJECTIONS
    assert limit == 2_147_483_647, "Keep the signed 32-bit limit."
    reports: list[SourceRejection] = []
    rejections = SourceRejections(reports.append)
    fence = SourceFence("w1", "local", "w1")
    error = SourceIdentityError("foreign_workspace", supplied=1)
    failure = fence.rejection("ingest", error)
    # Seed just the affected bucket so the production limit remains in force.
    rejections._counts[failure.provider_tag[0], failure.reason] = limit - 2
    for _ in range(3):
        with pytest.raises(SourceIdentityError), rejections.command(fence, "ingest"):
            raise error
    assert [report.rejected for report in reports] == [limit - 1, limit, limit], (
        "Report every rejection without wrapping or exceeding the signed limit."
    )
