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
from ishiban.storage.source_fence import SourceRejection, SourceRejections

if typ.TYPE_CHECKING:
    from pathlib import Path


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
            with pytest.raises(error, match=reason) as caught:
                await handle.ingest(event, first, raw=b"private-payload")
            message = str(caught.value)
            assert message.startswith(f"operation=source.ingest reason={reason} "), (
                "The caller must be able to distinguish the rejection."
            )
            (report,) = reports
            reports.clear()
            assert report.reason == reason, "Report the rejection type."
            assert report.rejected == attempt, "Count once across handles."
            assert str(report) == (
                f"{message} bucket={report.provider_tag[0]} rejected={attempt}"
            ), "Only command diagnostics include the count."
            assert "private-" not in message, "Do not log upstream identities."
            assert "w1" not in message, "Do not log the workspace."
            if reason == "stale_generation":
                assert "supplied=1 active=2" in message, "Report both generations."
        assert await store.snapshot() == before, "Rejected workers cannot advance."


def test_unstructured_identity_error_is_not_logged() -> None:
    """Only a validated rejection can supply safe fields for the diagnostic.

    Raises
    ------
    SourceIdentityError
        Raised inside the command and caught by the test.
    """
    reports: list[SourceRejection] = []
    with (
        pytest.raises(SourceIdentityError, match="private"),
        SourceRejections(reports.append).command(),
    ):
        raise SourceIdentityError("private")
    assert not reports, "An arbitrary exception message may contain source data."


def test_command_rejection_count_saturates() -> None:
    """Keep reporting the last representable count after a bucket fills.

    Raises
    ------
    SourceIdentityError
        Raised inside each command and caught by the test.
    """
    limit = source_fence.MAX_REJECTIONS
    assert limit == 2_147_483_647, "Keep the signed 32-bit limit."
    reports: list[SourceRejection] = []
    rejections = SourceRejections(reports.append)
    failure = SourceRejection("ingest", "foreign_workspace", "a123", "b456", 1, None)
    # Seed just the affected bucket so the production limit remains in force.
    rejections._counts[failure.provider_tag[0], failure.reason] = limit - 2
    for _ in range(3):
        with pytest.raises(SourceIdentityError), rejections.command():
            raise SourceIdentityError(failure)
    assert [report.rejected for report in reports] == [limit - 1, limit, limit], (
        "Report every rejection without wrapping or exceeding the signed limit."
    )
