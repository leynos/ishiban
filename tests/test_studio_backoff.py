"""Check when Studio reuses its cache, waits after a failure or refreshes."""

import datetime as dt
import typing as typ
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ishiban import studio_lody_sync
from ishiban.storage import remote_cache_clock
from ishiban.storage.remote_cache import (
    RemoteCacheStore,
    SyncWatermark,
    truncate_utf8_bytes,
)
from ishiban.studio_lody_sync import (
    MAX_BACKOFF_SECONDS,
    backoff_seconds,
    future_utc_iso,
    record_sync_failure,
)
from ishiban.studio_responses import cached_outcome

if typ.TYPE_CHECKING:
    import pathlib

_START = dt.datetime(2026, 12, 11, 21, tzinfo=dt.UTC)
_OFFSETS = st.integers(-3_000_000, 3_000_000)
_STATUSES = st.sampled_from(["ok", "not_modified", "error"])


def _at(microseconds: int) -> str:
    """Stamp an instant near the fixed start, as the cache would.

    Returns
    -------
    str
        Cache timestamp for the instant.
    """
    return remote_cache_clock.cache_stamp(_START + dt.timedelta(0, 0, microseconds))


@given(first=_OFFSETS, second=_OFFSETS)
def test_stamps_sort_in_time_order(first: int, second: int) -> None:
    """String comparison decides expiry, so it must follow the clock."""
    assert (_at(first) < _at(second)) == (first < second), (
        "Stamps must sort in the order of their instants."
    )


def test_expiry_on_a_whole_second_sorts_before_later_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expiry without a fraction must not outlast the reads that follow it."""
    clock = mock.Mock(wraps=dt.datetime)
    clock.now.return_value = _START
    monkeypatch.setattr(
        studio_lody_sync, "dt", mock.Mock(datetime=clock, timedelta=dt.timedelta)
    )
    expiry = future_utc_iso(0)
    assert expiry < _at(500_000), f"{expiry} must precede a read half a second later."


@given(failures=st.integers(1, 10_000), retry_after=st.none() | st.integers(-5, 0))
def test_backoff_grows_to_its_cap(failures: int, retry_after: int | None) -> None:
    """Repeated failures wait longer, without the provider naming a delay."""
    delay = backoff_seconds(failures, retry_after)
    assert 30 <= delay <= MAX_BACKOFF_SECONDS, "Keep the delay within its bounds."
    following = backoff_seconds(failures + 1, retry_after)
    assert following == min(MAX_BACKOFF_SECONDS, delay * 2), (
        "Double the delay until the cap."
    )


@given(failures=st.integers(1, 10_000), retry_after=st.integers(1, 86_400))
def test_provider_delay_wins(failures: int, retry_after: int) -> None:
    """A positive ``Retry-After`` replaces the calculated delay."""
    assert backoff_seconds(failures, retry_after) == retry_after, (
        "Wait for as long as the provider asked."
    )


@pytest.mark.asyncio
async def test_failures_accumulate_and_keep_the_last_read(
    tmp_path: pathlib.Path,
) -> None:
    """Each failure lengthens the wait and leaves the last good read time."""
    cache = RemoteCacheStore(tmp_path / "cache")
    await cache.initialize()
    try:
        await cache.write_watermark(
            SyncWatermark("github_issues_list", "a/b", _at(0), _at(0), "ok", 'W/"1"')
        )
        for expected in (1, 2):
            await record_sync_failure(
                cache, "github_issues_list", "a/b", ("http", None)
            )
            mark = await cache.read_watermark("github_issues_list", "a/b")
            assert mark is not None, "Record the failure."
            assert (mark.consecutive_failures, mark.fetched_at, mark.etag) == (
                expected,
                _at(0),
                'W/"1"',
            ), "Count failures without losing the last successful read."
    finally:
        await cache.close()


def _mark(expires: int, retry: int | None, status: str) -> SyncWatermark:
    """Describe the last read of one resource by its offsets from the start.

    Returns
    -------
    SyncWatermark
        Watermark read just before the start.
    """
    return SyncWatermark(
        resource_kind="github_issues_list",
        scope_key="a/b",
        fetched_at=_at(-1),
        expires_at=_at(expires),
        last_status=status,
        last_error_category="http",
        retry_after_at=None if retry is None else _at(retry),
    )


@given(
    expires=_OFFSETS,
    delay=st.integers(1, 3_000_000),
    status=_STATUSES,
    force=st.booleans(),
)
def test_backoff_holds_even_when_forced(
    *, expires: int, delay: int, status: str, force: bool
) -> None:
    """Nothing reads the provider again before the time it was given."""
    outcome = cached_outcome(_mark(expires, delay, status), _at(0), force=force)
    assert outcome is not None, "Wait for the retry time."
    assert (outcome.freshness, outcome.error_category) == ("stale", "http"), (
        "Say why the data is old."
    )


@given(
    expires=_OFFSETS,
    retry=st.none() | st.integers(-3_000_000, 0),
    status=_STATUSES,
)
def test_reuse_needs_an_unexpired_success(
    expires: int, retry: int | None, status: str
) -> None:
    """After any backoff, only a fresh success avoids a new read."""
    mark = _mark(expires, retry, status)
    assert cached_outcome(mark, _at(0), force=True) is None, "A forced read is due."
    is_success = status != "error"
    outcome = cached_outcome(mark, _at(0), force=False)
    assert (outcome is not None) == (is_success and expires > 0), (
        "Reuse a success until it expires."
    )
    assert outcome is None or outcome.freshness == "cached", "Label the reuse."


@given(text=st.text(max_size=60), limit=st.integers(0, 80))
def test_truncation_keeps_the_longest_whole_prefix(text: str, limit: int) -> None:
    """Cut between characters, as late as the limit allows."""
    kept, is_truncated = truncate_utf8_bytes(text, max_bytes=limit)
    assert text.startswith(kept), "Keep a prefix."
    assert len(kept.encode()) <= limit, "Stay within the limit."
    assert is_truncated == (kept != text), "Report every cut."
    longer = text[: len(kept) + 1]
    assert not is_truncated or len(longer.encode()) > limit, "Cut no earlier."
