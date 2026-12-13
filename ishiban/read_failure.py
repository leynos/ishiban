"""Classify expected read failures without exposing exception detail.

``ishiban.lody`` and ``ishiban.github_pr`` share these fixed categories at
their read boundaries.
"""

import msgspec

from ishiban.protocol import ProtocolError


def read_failure_category(error: BaseException) -> str:
    """Return a fixed category shared by bounded Lody and GitHub reads.

    Returns
    -------
    str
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
