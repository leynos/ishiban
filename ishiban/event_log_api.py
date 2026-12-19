"""Expose the local session chronology without an observer dependency."""

import typing as typ

import falcon

from ishiban.event_log import LogQuery, LogUnavailableError

_MAX_FILTER = 256

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.event_log import EventLog


def _filter(request: asgi.Request, key: str) -> str:
    """Bound a literal filter, for example a repository name.

    Returns
    -------
    str
        Trimmed text or an empty unrestricted filter.

    Raises
    ------
    falcon.HTTPInvalidParam
        For excessively long filters.
    """
    value = request.get_param(key) or ""
    if len(value) > _MAX_FILTER:
        message = "Maximum length is 256."
        raise falcon.HTTPInvalidParam(message, key)
    return value.strip()


class EventLogResource:
    """Serve only local, workspace-bound pages."""

    def __init__(self, log: EventLog) -> None:
        """Bind the local read port."""
        self._log = log

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Read a page, for example GET /api/v1/event-log?q=failed.

        Raises
        ------
        falcon.HTTPServiceUnavailable
            When the collector has yet to publish the index.
        """
        query = LogQuery(
            before=req.get_param_as_int("before", min_value=1, max_value=2**53 - 1),
            repository=_filter(req, "repository"),
            config=_filter(req, "config"),
            search=_filter(req, "q"),
        )
        resp.set_header("Cache-Control", "no-store")
        try:
            resp.media = await self._log.page(query)
        except LogUnavailableError as error:
            raise falcon.HTTPServiceUnavailable(retry_after=5) from error
