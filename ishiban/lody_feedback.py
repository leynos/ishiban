"""Reduce Lody's fixed warning and error envelopes to safe admission facts."""

import dataclasses as dc
import email.utils
import math
import re
import typing as typ

import msgspec

_ROOM = re.compile(
    rb"\[session\.observe\] \[([A-Za-z0-9_-]{1,256})\] "
    rb"rate limited, retrying in ([0-9]{1,10})s: "
)
_LIMIT = 8192
_PREFIX = 384

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@dc.dataclass(frozen=True, slots=True)
class Feedback:
    """A classification, never the original message or upstream headers."""

    kind: typ.Literal["success", "limited", "auth", "failure"] = "failure"
    minimum: float = 0


def _delay(value: object, now: float, *, absolute: bool = False) -> float:
    """Read delta seconds, Unix reset seconds or an HTTP date.

    Returns
    -------
    float
        A non-negative floor in seconds, or zero for invalid input.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return 0
    try:
        if isinstance(value, str) and not value.isdecimal():
            date = email.utils.parsedate_to_datetime(value)
            return max(0, date.timestamp() - now) if date.tzinfo else 0
        number = float(value)
        if math.isfinite(number):
            return max(0, number - now if absolute else number)
    except ValueError, OverflowError, OSError:
        return 0
    return 0


def _headers(context: dict[str, object]) -> dict[str, object]:
    """Normalize header names without interpreting arbitrary text as headers.

    Returns
    -------
    dict
        For example, both Retry-After spellings use the same lookup.
    """
    headers = context.get("headers")
    if not isinstance(headers, dict):
        return {}
    return {str(key).lower(): value for key, value in headers.items()}


def _minimum(context: dict[str, object], now: float) -> float:
    """Extract only known retry hints from a structured error.

    Returns
    -------
    float
        For example, a later reset supersedes a shorter Retry-After.
    """
    fields = _headers(context)
    return max(
        _delay(context.get("retryAfter"), now),
        _delay(context.get("retryAfterMs"), now) / 1000,
        _delay(fields.get("retry-after"), now),
        _delay(fields.get("x-ratelimit-reset"), now, absolute=True),
        _delay(context.get("resetAt"), now, absolute=True),
        _delay(context.get("reset"), now, absolute=True),
        _delay(fields.get("ratelimit-reset"), now),
    )


def _error_detail(error: object) -> object:
    """Separate a bounded parenthesized CLI context from its headline.

    Returns
    -------
    object
        The decoded context or a non-dictionary value ignored by the caller.
    """
    if not isinstance(error, str):
        return error
    if len(error) > _LIMIT or not error.endswith(")"):
        return None
    _, _, suffix = error.partition(" (")
    try:
        return msgspec.json.decode(suffix[:-1])
    except msgspec.DecodeError:
        return None


def _contexts(body: dict[str, object]) -> list[dict[str, object]]:
    """Follow only the error context and its explicit Streams wrapper.

    Returns
    -------
    list
        Unrelated result fields, notes and history are never searched.
    """
    error = _error_detail(body.get("error"))
    contexts = [body]
    if isinstance(error, dict):
        contexts.append(error)
    for item in tuple(contexts):
        nested = item.get("streamsContext")
        if isinstance(nested, dict):
            contexts.append(nested)
    return contexts


def classify(raw: bytes, now: float) -> Feedback:
    """Classify an auxiliary envelope or a workspace observer refusal.

    Returns
    -------
    Feedback
        For example, a success containing a quoted 429 stays successful.
    """
    try:
        body = msgspec.json.decode(raw)
    except msgspec.DecodeError:
        return Feedback()
    match body:
        case list():
            return Feedback("success")
        case dict():
            return _envelope(body, now)
        case _:
            return Feedback()


def _codes(contexts: list[dict[str, object]]) -> set[int | str]:
    """Select scalar codes only from the error and Streams context.

    Returns
    -------
    set
        Never includes values from arbitrary nested data.
    """
    return {
        value
        for item in contexts
        for key in ("code", "originalCode", "status", "error")
        if isinstance(value := item.get(key), int | str)
    }


def _envelope(body: dict[str, object], now: float) -> Feedback:
    """Ignore nested result data in a successful response.

    Returns
    -------
    Feedback
        Only a typed negative envelope can alter the shared cooldown.
    """
    if body.get("ok") is True:
        return Feedback("success")
    contexts = _contexts(body)
    values = _codes(contexts)
    if values.intersection({
        429,
        "429",
        "rate_limited",
        "HTTP 429",
        "space egress rate limited",
    }):
        return Feedback("limited", max(_minimum(item, now) for item in contexts))
    if values.intersection({401, 403, "401", "403", "unauthorized", "forbidden"}):
        return Feedback("auth")
    return _background_result(body)


def _background_result(body: dict[str, object]) -> Feedback:
    """Allow the unversioned list wrappers used by the background probes.

    Returns
    -------
    Feedback
        An error always outranks a stale result.
    """
    if body.get("ok") is False or "error" in body:
        return Feedback()
    if any(isinstance(body.get(key), list) for key in ("schedules", "waits", "result")):
        return Feedback("success")
    return Feedback()


@dc.dataclass(slots=True)
class RoomWarnings:
    """Keep at most one bounded prefix, even when stderr never terminates."""

    prefix: bytes = b""
    skipping: bool = False

    def _reset(self) -> None:
        """Discard the previous prefix when the next line begins."""
        self.prefix = b""
        self.skipping = False

    def _append(self, part: bytes) -> re.Match[bytes] | None:
        """Retain only the portion still needed to recognize an action.

        Returns
        -------
        re.Match or None
            A complete retry action, even before the error text arrives.
        """
        self.prefix += part[: _PREFIX - len(self.prefix)]
        return _ROOM.match(self.prefix)

    def feed(self, chunk: bytes) -> cabc.Iterator[tuple[str, int]]:
        """Recognize only the 0.126 session observer retry action at line start.

        Yields
        ------
        tuple
            Room and rounded delay, without the arbitrary diagnostic suffix.
        """
        for index, part in enumerate(chunk.split(b"\n")):
            if index:
                self._reset()
            if self.skipping:
                continue
            match = self._append(part)
            if match:
                self.skipping = True
                self.prefix = b""
                yield match[1].decode("ascii"), int(match[2]) + 1
            elif len(self.prefix) == _PREFIX:
                self.skipping = True
