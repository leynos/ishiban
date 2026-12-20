"""Check independent native and catalogue source updates across write orders."""

import hypothesis
import msgspec
from hypothesis import strategies as st
from test_collector_enrichment import _catalogue_entry
from test_peer_native_status import _NATIVE

from ishiban.background_state import BackgroundTaskTracker
from ishiban.session_registry import LEGACY_PROVIDER
from ishiban.storage.background_sources import (
    merge_native_sources,
    retain_peer_native_status,
)

_CATALOGUE = st.lists(st.sampled_from(("schedule", "automation", "other")), unique=True)


@hypothesis.given(st.lists(st.booleans() | _CATALOGUE, min_size=2, max_size=30))
def test_peer_writes_preserve_independent_sources(
    writes: list[bool | list[str]],
) -> None:
    """Catalogue writes own the other labels while only probes clear native work."""
    entry = _catalogue_entry("peer")
    catalogue: list[str] = []
    native = False
    for write in writes:
        previous: dict[str, object] = {
            "sessionId": entry.session_id,
            "backgroundTaskSources": entry.background_task_sources,
        }
        if isinstance(write, bool):
            native = write
            # A stale probe may have observed different non-native memberships.
            probe = msgspec.structs.replace(
                entry,
                has_background_task=True,
                background_task_sources=["old", _NATIVE] if native else ["old"],
            )
            merged = merge_native_sources("peer", probe, previous)
            assert merged is not None, "Valid stored labels allow publication."
            entry = merged
        else:
            catalogue = write.copy()
            refresh = msgspec.structs.replace(
                entry, background_task_sources=write, has_background_task=bool(write)
            )
            entry = retain_peer_native_status("peer", refresh, previous)
        expected = [*catalogue, _NATIVE] if native else catalogue
        assert entry.background_task_sources == expected, "Keep both contributions."
        assert entry.has_background_task is bool(expected), "Derive the badge."


@hypothesis.given(
    st.none() | st.integers() | st.dictionaries(st.text(), st.none()),
    _CATALOGUE,
)
def test_invalid_peer_sources_block_only_peer_probes(
    invalid: object, labels: list[str]
) -> None:
    """Reject malformed saved labels without consulting them for primary writes."""
    entry = _catalogue_entry("primary")
    for sources in (invalid, "schedule", [*labels, invalid]):
        previous: dict[str, object] = {
            "sessionId": entry.session_id,
            "backgroundTaskSources": sources,
        }
        assert merge_native_sources("peer", entry, previous) is None, (
            "Never replace unreadable peer contributions."
        )
        assert merge_native_sources(LEGACY_PROVIDER, entry, previous) is entry, (
            "Primary probes already carry authoritative sources."
        )
    stored: dict[str, object] = {
        "sessionId": entry.session_id,
        "backgroundTaskSources": [*labels, _NATIVE],
    }
    assert retain_peer_native_status(LEGACY_PROVIDER, entry, stored) is entry, (
        "Primary metadata does not inherit stored native membership."
    )


@hypothesis.given(
    st.lists(
        st.dictionaries(st.sampled_from(("a", "b", "c")), st.booleans()), min_size=2
    )
)
def test_reconcile_native_preserves_omitted_sessions(
    snapshots: list[dict[str, bool]],
) -> None:
    """A partial reconciliation only replaces memberships it actually reports."""
    tracker = BackgroundTaskTracker()
    tracker.hydrate_from_sources([("a", frozenset({"schedule", _NATIVE}))])
    latest = {"a": True}
    for snapshot in snapshots:
        tracker.reconcile_native({
            session: msgspec.structs.replace(
                _catalogue_entry(session),
                background_task_sources=[_NATIVE] if active else ["schedule"],
                has_background_task=True,
            )
            for session, active in snapshot.items()
        })
        latest.update(snapshot)
        assert tracker.native_background_sessions == {
            key for key, active in latest.items() if active
        }, "Use the last reported status for each session."
        assert tracker.schedule_sessions == {"a"}, "Keep independent schedules."
