"""Define which source owns shared collector health and receipt time.

Observation, enrichment and presentation use the same domain rule. Both
primary and secondary sources contribute to the workspace journal. Only
the primary source can advance the shared collector's health and heartbeat.
"""

import typing as typ

from ishiban.session_registry import LEGACY_PROVIDER as COLLECTOR_PROVIDER


def owns_collector(provider: str) -> bool:
    """Identify the source allowed to update shared health and receipt time.

    Returns
    -------
    bool
        For example, a secondary ready event cannot mark the collector ready.
    """
    return provider == COLLECTOR_PROVIDER


type ReceiptTarget = typ.Literal["collector", "source"]


def receipt_target(provider: str) -> ReceiptTarget:
    """Choose the heartbeat that an accepted observation may advance.

    Returns
    -------
    ReceiptTarget
        For example, a secondary provider advances only its own source row.
    """
    if owns_collector(provider):
        return "collector"
    return "source"
