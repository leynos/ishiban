"""Report the shared Lody command counts through HTTP and MCP.

Both entry points return the same body. It holds fixed operation names and
totals only, never identifiers, arguments, credentials or command output.
"""

import copy
import dataclasses as dc
import datetime as dt
import typing as typ

import falcon

from ishiban.lody_admission import ACTIVE, DeferredError
from ishiban.lody_allowance import WINDOW_SECONDS
from ishiban.mcp_contract import Tool, ToolError, board_schema

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from falcon import asgi

    from ishiban.lody_allowance import Allowance
    from ishiban.lody_budget import Budget
    from ishiban.mcp_contract import Frame

_UNAVAILABLE = "Lody usage counts are unavailable."


def _iso(moment: float) -> str | None:
    """Format stored wall-clock seconds.

    Returns
    -------
    str or None
        None for zero, which means that nothing is recorded.
    """
    return dt.datetime.fromtimestamp(moment, dt.UTC).isoformat() if moment else None


def _allowance(allowance: Allowance, now: float) -> Frame:
    """Describe the collector's optional reading in the current window.

    Returns
    -------
    dict
        ``availableAt`` is null while allowance remains. It is also null when
        the limit is zero, because then no wait helps.
    """
    # A report must not rewrite the shared file, so settle a copy.
    allowance = copy.deepcopy(allowance)
    allowance.settle(now)
    opens = allowance.opens_at()
    return {
        "limitKilobytes": allowance.limit,
        "chargedKilobytes": allowance.spent,
        "chargedStarts": len(allowance.charges),
        "measuredStarts": sum(charge.is_measured for charge in allowance.charges),
        "windowSeconds": WINDOW_SECONDS,
        "availableAt": _iso(opens or 0),
    }


def _report(state: Budget, now: float) -> Frame:
    """Translate stored totals without the opaque keys beside them.

    Returns
    -------
    dict
        Null ``countedSince`` before the first count.
    """
    return {
        "countedSince": _iso(state.usage.since),
        "operations": state.usage.rows(),
        "optionalAllowance": _allowance(state.allowance, now),
        "roomRefusals": state.rooms,
        "workspaceRefusals": state.refused,
        # Only optional checks are measured, so no total exists. See lody-egress.md.
        "transferredBytes": None,
    }


async def read_usage(_args: Frame) -> Frame:
    """Read the totals that the collector and server share.

    Returns
    -------
    dict
        One row per operation, with ``transferredBytes`` always unknown.

    Raises
    ------
    ToolError
        If this process has no shared budget or cannot read it.
    """
    admission = ACTIVE.get()
    if admission is None:
        raise ToolError(503, _UNAVAILABLE)
    try:
        return await admission.inspect(
            lambda state: _report(state, admission.clock())
        )
    except DeferredError:
        raise ToolError(503, _UNAVAILABLE) from None


@dc.dataclass(frozen=True, slots=True)
class LodyUsageResource:
    """Serve ``/api/v1/lody-usage`` for an operator's command line."""

    read: cabc.Callable[[Frame], cabc.Awaitable[Frame]]

    async def on_get(self, _req: asgi.Request, resp: asgi.Response) -> None:
        """Return the totals, or 503 when the shared file cannot be read.

        Raises
        ------
        falcon.HTTPServiceUnavailable
            If the counts cannot be read.
        """
        resp.cache_control = ("no-store",)
        try:
            resp.media = await self.read({})
        except ToolError as error:
            raise falcon.HTTPServiceUnavailable(title=error.message) from None


def mount_usage(app: asgi.App) -> Tool:
    """Bind both entry points to the same report.

    Returns
    -------
    Tool
        The ``lody_usage`` operation.
    """
    app.add_route("/api/v1/lody-usage", LodyUsageResource(read_usage))
    return Tool(
        "lody_usage",
        "Count Lody commands by operation. Total transferred bytes are unknown.",
        board_schema(),
        read_usage,
    )
