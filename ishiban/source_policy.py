"""Define which source owns shared collector health and receipt time.

Observation, enrichment and presentation use the same domain rule. Both
primary and secondary sources contribute to the workspace journal. Only
the primary source can advance the shared collector's health and heartbeat.
"""

from ishiban.session_registry import LEGACY_PROVIDER as COLLECTOR_PROVIDER


def owns_collector(provider: str) -> bool:
    """Identify the source allowed to update shared health and receipt time.

    Returns
    -------
    bool
        For example, a secondary ready event cannot mark the collector ready.
    """
    return provider == COLLECTOR_PROVIDER


def observation_label(provider: str) -> str:
    """Keep established labels for original sessions without mislabelling peers.

    Returns
    -------
    str
        For example, a local event is attributed to session.observe.
    """
    return "lody.observe" if owns_collector(provider) else "session.observe"
