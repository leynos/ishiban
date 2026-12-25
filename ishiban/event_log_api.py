"""Serve the event log at ``GET /api/v1/event-log`` for the ``/log`` page.

The resource reads through the ``EventLog`` port of ``ishiban.event_log`` and
needs no observer. ``ishiban.api.create_app`` mounts it. A page holds at most
80 entries. ``LogUnavailableError``, raised while the index is missing or
damaged, becomes HTTP 503 with a ``Retry-After`` header. The JSON field names
exist only in this adapter.
"""

import dataclasses as dc
import typing as typ

import falcon

from ishiban import diagnostics
from ishiban.event_log import LogQuery, LogUnavailableError

_LOGGER = diagnostics.get_logger("ishiban.event_log_api")
_MAX_FILTER = 256

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.event_log import EventLog, LogEntry, LogPage


def _entry(entry: LogEntry) -> dict[str, object]:
    """Name one entry's fields for the browser.

    Returns
    -------
    dict
        The domain fields, with the session ID as ``sessionId``.
    """
    fields = dc.asdict(entry)
    fields["sessionId"] = fields.pop("session_id")
    return fields


def _frame(page: LogPage) -> dict[str, object]:
    """Render one page as the browser's frame.

    Returns
    -------
    dict
        For example, ``next`` is the cursor to pass back as ``before``. Only a
        first page carries ``repositories`` and ``configs``.
    """
    frame: dict[str, object] = {
        "workspaceId": page.workspace_id,
        "indexedThrough": page.indexed_through,
        "entries": [_entry(entry) for entry in page.entries],
        "next": page.next_before,
    }
    if page.repositories is not None:
        frame["repositories"] = list(page.repositories)
    if page.configs is not None:
        frame["configs"] = list(page.configs)
    return frame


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
        self._is_available = True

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
            page = await self._log.page(query)
        except LogUnavailableError as error:
            self._report(error)
            raise falcon.HTTPServiceUnavailable(retry_after=5) from error
        self._report()
        resp.media = _frame(page)

    def _report(self, error: LogUnavailableError | None = None) -> None:
        """Log only a change, however often someone reads a missing index."""
        if self._is_available is (error is None):
            return
        self._is_available = error is None
        if error is None:
            _LOGGER.info("operation=event_log.read outcome=recovered")
            return
        cause = error.__cause__ if isinstance(error.__cause__, Exception) else error
        _LOGGER.warning(
            "operation=event_log.read outcome=unavailable "
            f"error_class={diagnostics.source_failure_category(cause)}"
        )
