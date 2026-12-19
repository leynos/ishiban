"""Classify expected read failures without exposing exception detail.

``ishiban.github_pr``, ``ishiban.native_status_reader`` and
``ishiban.session_status`` classify failures at their read boundaries.
``ishiban.background_diagnostics`` reuses the same categories when logging
failures from the scheduled automation and schedule reads. The Lody CLI
transport itself raises the underlying ``ProtocolError`` and ``OSError`` these
callers classify.
"""

import typing as typ

import msgspec

from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    from ishiban.domain import ProbeFailureCategory


def read_failure_category(error: BaseException) -> ProbeFailureCategory:
    """Return a fixed category shared by bounded Lody and GitHub reads.

    Returns
    -------
    ProbeFailureCategory
        ``deadline``, ``protocol`` or ``cli``.

    Examples
    --------
    >>> read_failure_category(TimeoutError())
    'deadline'
    """
    match error:
        case TimeoutError():
            return "deadline"
        case ProtocolError() | msgspec.DecodeError():
            return "protocol"
        case _:
            return "cli"
