"""Check the adapter boundary between untrusted reader callbacks and SessionReads."""

from unittest import mock

import msgspec
import pytest

from ishiban.observation import ProtocolError
from ishiban.provider_read import UpstreamSessionMissingError, read_provider
from ishiban.session_read_results import ReadResult, ReadStatus
from ishiban.session_registry import ExternalSessionRef

_OWNER = ExternalSessionRef("local", "remote", "s1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (UpstreamSessionMissingError, ReadResult(ReadStatus.MISSING, 5)),
        (OSError, ReadResult(ReadStatus.UNAVAILABLE, 5, failure_category="cli")),
        (
            ProtocolError,
            ReadResult(ReadStatus.UNAVAILABLE, 5, failure_category="protocol"),
        ),
        (
            msgspec.DecodeError,
            ReadResult(ReadStatus.UNAVAILABLE, 5, failure_category="protocol"),
        ),
    ],
)
async def test_provider_failures_are_typed(
    error: type[Exception], expected: ReadResult[object]
) -> None:
    """Preserve the execution basis independently of the private cache revision."""
    read = mock.AsyncMock(side_effect=error("private endpoint"))
    result = await read_provider(read, _OWNER, 7, 5)
    read.assert_awaited_once_with("s1", 7)
    assert result == expected, "Classify the failure before the application sees it."


@pytest.mark.asyncio
async def test_provider_timeout_belongs_to_the_enclosing_deadline() -> None:
    """An adapter timeout remains distinguishable from other operating system errors."""
    with pytest.raises(TimeoutError):
        await read_provider(mock.AsyncMock(side_effect=TimeoutError), _OWNER, 7, 5)
