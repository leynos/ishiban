"""Prove that the API releases every resource it owns at shutdown."""

import typing as typ

import pytest

from ishiban.api_routes import Lifecycle
from ishiban.observation import ProtocolError


@pytest.mark.asyncio
async def test_shutdown_closes_everything_after_one_failure() -> None:
    """A reader that fails to close cannot strand later readers or the store."""
    closed: list[str] = []

    class _Resource:
        """Record its close, then optionally fail."""

        def __init__(self, name: str, *, fails: bool = False) -> None:
            """Name the resource and choose its outcome."""
            self.name = name
            self.fails = fails

        async def close(self) -> None:
            """Record the call.

            Raises
            ------
            ProtocolError
                When this resource is scripted to fail.
            """
            closed.append(self.name)
            if self.fails:
                message = "close failed"
                raise ProtocolError(message)

    lifecycle = Lifecycle(
        typ.cast("typ.Any", _Resource("store")),
        (_Resource("first", fails=True), _Resource("second")),
    )
    with pytest.raises(ProtocolError):
        await lifecycle.process_shutdown({}, {})
    assert closed == ["first", "second", "store"], "Close in order, store last."
