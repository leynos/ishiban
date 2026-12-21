"""Check refresh output at the logging boundary separately from admission."""

from unittest import mock

import pytest

from ishiban import diagnostics
from ishiban.collector_health import RefreshResult, catalogue_warning
from ishiban.source_refresh import RefreshDiagnostics, RefreshReports, RefreshSink


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (OSError("private payload"), "OSError"),
        (TimeoutError("private payload"), "TimeoutError"),
        (type("private provider", (OSError,), {})("private payload"), "Exception"),
        (type("E" * 65, (OSError,), {})("private payload"), "Exception"),
    ],
)
def test_refresh_sink_emits_only_fixed_fields(error: OSError, category: str) -> None:
    """Check the exact warning fields independently of the scheduling code."""
    logger = mock.Mock(spec=diagnostics.LoggerSink)
    sink = RefreshSink("private-source", tagged=True, logger=logger)
    tag = diagnostics.identity_tag("private-source")
    assert sink.log_suffix == f" provider_tag={tag}", "Use the same pseudonym."
    sink.failure("unavailable", error)
    sink.failure("timeout", None)
    sink.failure("disabled", None)
    sink.deferrals(2)
    fields = (
        f"category=unavailable provider_tag={tag} error_class={category}",
        f"category=timeout provider_tag={tag}",
        f"category=disabled provider_tag={tag}",
        f"category=deferrals provider_tag={tag} total=2",
    )
    expected = [mock.call.warning(f"operation=source.refresh {row}") for row in fields]
    assert logger.mock_calls == expected, "Exclude private IDs and provider payloads."


def test_refresh_counters_are_independent_of_reporting() -> None:
    """An unbound diagnostic counter owns its state and exposes copies."""
    counters = RefreshDiagnostics()
    counters.note("deferred")
    before = counters.outcome_counts()
    counters.note("unavailable")
    assert before["source.refresh.unavailable"] == 0, "Retain the old snapshot."
    assert counters.deferred_total == 1, "Keep deferrals across failures."
    assert counters.outcome_counts()["source.refresh.unavailable"] == 1, (
        "A failure needs no logging sink to count."
    )


@pytest.mark.parametrize(
    ("result", "warning"),
    [
        ("timeout", "Catalogue refresh timed out. Associations may be stale."),
        ("unavailable", "Catalogue refresh unavailable; associations may be stale."),
    ],
)
def test_refresh_failure_wording(result: RefreshResult, warning: str) -> None:
    """Only health presentation translates typed failures to public wording."""
    assert catalogue_warning(result) == warning, "Preserve the existing health summary."


def test_refresh_failure_is_counted_and_reported_once() -> None:
    """Connect one provider failure to the corresponding counter and sink."""
    sink = mock.Mock(spec=RefreshSink)
    reports = RefreshReports(sink)
    failure = OSError("provider unavailable")
    reports.failed("unavailable", failure)
    sink.failure.assert_called_once_with("unavailable", failure)
    assert reports.diagnostics.outcome_counts()["source.refresh.unavailable"] == 1, (
        "Count one failure independently of the sink."
    )


def test_shared_worker_counters_saturate_without_adding_labels() -> None:
    """Neither a busy worker nor an unexpected label may grow the counter set."""
    counts = {"timeout": 2_147_483_646}
    diagnostics.increment_outcome(counts, "timeout")
    diagnostics.increment_outcome(counts, "timeout")
    with pytest.raises(KeyError):
        diagnostics.increment_outcome(counts, "other")
    assert counts == {"timeout": 2_147_483_647}, "Keep the declared bounded label."
