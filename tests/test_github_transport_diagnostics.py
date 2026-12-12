"""Keep GitHub transport timing local, bounded, and identity-free."""

import asyncio
import logging
import typing as typ
from unittest import mock

import pytest
from test_pull_requests import PR_URL

from ishiban import github_transport
from ishiban.github_transport import read_github_result

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox


@pytest.mark.asyncio
async def test_transport_timing_uses_only_fixed_redacted_attributes(
    cmd_mox: CmdMox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A bounded GitHub read records timing without query or PR identity."""
    gh = cmd_mox.spy("gh").returns(stdout='{"data":{}}')
    with caplog.at_level(logging.DEBUG, logger="ishiban.github_transport"):
        await read_github_result([PR_URL])
    records = [
        record.getMessage()
        for record in caplog.records
        if record.name == "ishiban.github_transport"
    ]
    assert len(records) == 1, "One bounded transport call needs one timing record."
    assert "command_class=graphql" in records[0], "Only the command class is named."
    assert "deadline_class=45s" in records[0], "Only the deadline class is named."
    assert "outcome=ok" in records[0], "The success category is fixed."
    assert "elapsed_ms=" in records[0], "The record includes bounded elapsed time."
    assert PR_URL not in records[0], "A PR URL cannot enter timing diagnostics."
    assert caplog.records[-1].levelno == logging.DEBUG, (
        "Successful lookup timing remains quiet at the default log level."
    )
    assert len(gh.invocations) == 1, (
        "The timing test must exercise the real CLI adapter."
    )


@pytest.mark.parametrize(
    ("failure", "outcome"),
    [
        (TimeoutError("private detail"), "deadline"),
        (ValueError("private detail"), "error"),
    ],
)
@pytest.mark.asyncio
async def test_failed_transport_timing_uses_safe_category(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    outcome: str,
) -> None:
    """A failed read records a fixed category while preserving its exception."""
    monkeypatch.setattr(
        github_transport,
        "_read_github_result",
        mock.AsyncMock(side_effect=failure),
    )
    with (
        caplog.at_level(logging.WARNING, logger="ishiban.github_transport"),
        pytest.raises(type(failure), match="private detail"),
    ):
        await read_github_result([PR_URL])
    diagnostic = caplog.records[-1].getMessage()
    assert caplog.records[-1].levelno == logging.WARNING, (
        "Failed GraphQL timing must be visible at the default log level."
    )
    assert f"outcome={outcome}" in diagnostic, "Failed timing uses a fixed category."
    assert "private detail" not in diagnostic, "Exception text cannot enter timing."


@pytest.mark.asyncio
async def test_partial_transport_timing_is_operator_visible(
    cmd_mox: CmdMox, caplog: pytest.LogCaptureFixture
) -> None:
    """A syntactically valid GraphQL error still emits a warning category."""
    cmd_mox.spy("gh").returns(stdout='{"data":{},"errors":[{}]}')
    with caplog.at_level(logging.WARNING, logger="ishiban.github_transport"):
        await read_github_result([PR_URL])
    records = [
        record for record in caplog.records if record.name == "ishiban.github_transport"
    ]
    assert len(records) == 1, "One partial batch needs one operator-visible timing."
    assert records[0].levelno == logging.WARNING, (
        "Partial data is not a complete lookup."
    )
    assert "outcome=partial" in records[0].getMessage(), (
        "The warning must use the fixed partial category."
    )
    assert PR_URL not in records[0].getMessage(), "Timing must not expose PR identity."


@pytest.mark.asyncio
async def test_cancelled_transport_timing_is_not_a_failure_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Cancellation propagates and remains an informational control outcome."""
    monkeypatch.setattr(
        github_transport,
        "_read_github_result",
        mock.AsyncMock(side_effect=asyncio.CancelledError),
    )
    with (
        caplog.at_level(logging.INFO, logger="ishiban.github_transport"),
        pytest.raises(asyncio.CancelledError),
    ):
        await read_github_result([PR_URL])
    records = [
        record for record in caplog.records if record.name == "ishiban.github_transport"
    ]
    assert len(records) == 1, "A cancelled read retains one bounded timing record."
    assert records[0].levelno == logging.INFO, "Cancellation is not a warning."
    assert "outcome=cancelled" in records[0].getMessage(), (
        "The cancellation category remains fixed and identity-free."
    )
