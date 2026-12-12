"""Keep GitHub transport timing local, bounded, and identity-free."""

import logging
import typing as typ
from unittest import mock

import pytest
from test_github_pr_lookup import _install_scripted_output
from test_pull_requests import PR_URL

from ishiban import github_transport
from ishiban.github_transport import read_github_result

if typ.TYPE_CHECKING:
    import pathlib


@pytest.mark.asyncio
async def test_transport_timing_uses_only_fixed_redacted_attributes(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A bounded GitHub read records timing without query or PR identity."""
    _install_scripted_output(tmp_path, monkeypatch, "print('{\"data\":{}}')")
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


@pytest.mark.asyncio
async def test_transport_timeout_timing_uses_deadline_category(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A timeout records its fixed category while preserving the exception."""
    monkeypatch.setattr(
        github_transport,
        "_read_github_result",
        mock.AsyncMock(side_effect=TimeoutError("private detail")),
    )
    with (
        caplog.at_level(logging.DEBUG, logger="ishiban.github_transport"),
        pytest.raises(TimeoutError, match="private detail"),
    ):
        await read_github_result([PR_URL])
    diagnostic = caplog.records[-1].getMessage()
    assert "outcome=deadline" in diagnostic, "Timeout timing uses a fixed category."
    assert "private detail" not in diagnostic, "Exception text cannot enter timing."
