"""Adapt one fallible provider callback to the typed session read contract.

The session reader supplies a deadline, an admitted owner and a cache revision.
Activity, agent, recency and background adapters share this translation. No
wire exceptions or upstream payloads enter the returned failure outcomes.
"""

import typing as typ

import msgspec

from ishiban import session_read_diagnostics as report
from ishiban.observation import ProtocolError
from ishiban.read_failure import read_failure_category
from ishiban.session_read_results import ReadResult, ReadStatus, classify, verified

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ishiban.session_registry import ExternalSessionRef

type Lookup[T] = cabc.Callable[[str, int], cabc.Awaitable[T | None]]


class UpstreamSessionMissingError(LookupError):
    """Signal positive confirmation that the owner no longer has the session."""


async def read_provider[T](
    read: Lookup[T], owner: ExternalSessionRef, revision: int, basis: int
) -> ReadResult[T]:
    """Verify a single response and translate failures independently of siblings.

    Returns
    -------
    ReadResult[T]
        For example, a decoding failure returns an unavailable result with
        category protocol and the original execution basis.

    Raises
    ------
    TimeoutError
        The caller owns the deadline for both the permit and the read.
    """
    try:
        response = await read(owner.external_id, revision)
        value = verified(response, owner.external_id)
    except UpstreamSessionMissingError:
        return ReadResult(ReadStatus.MISSING, basis)
    except TimeoutError:
        raise
    except (OSError, ProtocolError, msgspec.DecodeError) as error:
        category = read_failure_category(error)
        report.provider_failure(owner, category)
        return ReadResult(ReadStatus.UNAVAILABLE, basis, failure_category=category)
    if value is None:
        if response is not None:
            report.skipped(owner, "invalid_payload")
        return ReadResult(ReadStatus.UNAVAILABLE, basis)
    return ReadResult(classify(value), basis, value)
