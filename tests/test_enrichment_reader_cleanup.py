"""Verify owned enrichment readers are all closed even when one close fails."""

import typing as typ
from unittest import mock

import pytest

from ishiban import enrichment_readers


@pytest.mark.asyncio
async def test_closing_readers_attempts_remaining_close_after_failure() -> None:
    """A close that finishes first and fails cannot leak the remaining reader."""
    first = mock.Mock(close=mock.AsyncMock())
    second = mock.Mock(close=mock.AsyncMock(side_effect=RuntimeError("close failed")))
    readers = typ.cast("enrichment_readers.OwnedReaders", (first, second))
    with pytest.raises(RuntimeError, match="close failed"):
        async with enrichment_readers.closing_readers(readers):
            pass
    second.close.assert_awaited_once()
    first.close.assert_awaited_once()
