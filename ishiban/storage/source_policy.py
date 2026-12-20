"""Choose journal labels and ownership of the shared collector projection.

JournalWriter, session_events and enrichment_commit all use the original
collector's namespace. Secondary events share the append cursor, but #140 owns
the transition to independent health and receipt-time projections.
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
