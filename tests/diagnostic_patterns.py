"""Define the ADR 0011 warnings that carry variable but bounded fields.

``diagnostic_assertions`` matches these patterns beside its list of fixed
messages. Add a message here only when part of it varies between records.
For example, ``CAPACITY_SUPPRESSED`` accepts any positive suppressed count.
"""

import re

CAPACITY_SUPPRESSED = re.compile(
    r"Lody metadata unavailable category=capacity suppressed=[1-9][0-9]*\Z"
)
# The observer diagnostics carry a bounded headline: prefix, headline and the
# literal suffix are all fixed, and the headline is capped at 200 characters by
# the recorder. Matching the whole form keeps a suffix-only lookalike out.
_PEER_TAG = r" provider_tag=[0-9a-f]{16}\Z"
SOURCE_REFRESH = re.compile(
    r"operation=source\.refresh category=(?:timeout|disabled) "
    r"provider_tag=[0-9a-f]{16}\Z"
)
OBSERVER_DIAGNOSTIC = re.compile(
    r"Lody observer error: .{1,200}; still following the observer\.",
    re.DOTALL,
)
OBSERVER_FAILURE = re.compile(
    r"Observer source failed\. error_class=[A-Za-z_][A-Za-z0-9_]{0,63}"
)
PARTIAL_PUBLICATION = re.compile(
    r"operation=catalogue\.publish_partial session_count=[0-9]{1,19} incomplete=true\Z"
)
OBSERVER_REFUSAL = re.compile(
    r"(?:Lody|Source) refused the observer; reconnecting in [1-9][0-9]* s\."
)
GITHUB_APP_TIMING = re.compile(
    r"operation=github_transport command_class=graphql deadline_class=45s "
    r"outcome=(?:partial|deadline|protocol|auth|not_installed|rate_limited|http|error) "
    r"elapsed_ms=(?P<elapsed>0|[1-9][0-9]{0,4})\Z"
)
GITHUB_APP_MAX_ELAPSED_MS = 60_000
_COUNT = r"(?:unknown|0|[1-9][0-9]{0,5})"
GITHUB_APP_EVENTS = re.compile(
    r"operation=github_transport (?:event=rate_limited "
    rf"retry_after_seconds={_COUNT} remaining={_COUNT}"
    r"|event=token_retry attempt=2 "
    r"outcome=(?:deadline|protocol|auth|not_installed|rate_limited|http|error))\Z"
)
BACKGROUND_PROBE_FAILURE = re.compile(
    r"Background probe unavailable source=(?:automation|schedule) "
    r"category=(?:deadline|protocol|cli)\Z"
)
NATIVE_SWEEP_FAILURE = re.compile(
    r"Native background sweep probes unavailable "
    r"category=(?:deadline|protocol|cli|unavailable) "
    r"count=(?P<count>[1-9][0-9]?)\Z"
)

_STORAGE = r"category=storage error=[A-Za-z_][A-Za-z_0-9]{0,63}"
_TIMEOUT = r"category=deadline timeout=[0-9]{1,6}(?:\.[0-9]{1,10})?(?:e[+-][0-9]{2,3})?"
_READ_TAGS = r" workspace_tag=[0-9a-f]{16} session_tag=[0-9a-f]{16}"
_PURGED_ROWS = r" rows=[1-9][0-9]{0,5}"
WARNING_PATTERNS = {
    "ishiban.collector_log": (
        re.compile(
            r"operation=event_log\.index outcome=unavailable "
            r"error_class=[A-Za-z_][A-Za-z0-9_]{0,63} "
            r"after=(?:None|[0-9]{1,19}) journal_id=(?:None|[0-9]{1,19}) "
            r"attempt=[1-9][0-9]{0,9} failures=[1-9][0-9]{0,9} "
            r"retry_seconds=[0-9]{1,6}(?:\.[0-9]{1,6})?\Z"
        ),
    ),
    "ishiban.event_log_api": (
        re.compile(
            r"operation=event_log\.read outcome=unavailable "
            r"error_class=[A-Za-z_][A-Za-z0-9_]{0,63}\Z"
        ),
    ),
    "ishiban.storage.remote_cache": (
        re.compile(r"Remote cache purged reason=eviction" + _PURGED_ROWS),
        # A new App can find a cache that holds only links, so none is valid.
        re.compile(r"Remote cache purged reason=identity rows=(?:0|[1-9][0-9]{0,5})\Z"),
    ),
    "ishiban.studio_github": (
        re.compile(r"Remote cache purged reason=access_revoked" + _PURGED_ROWS),
    ),
    "ishiban.studio_github_readers": (
        re.compile(r"Roadmap summary unavailable category=malformed_export\Z"),
    ),
    "ishiban.studio_roadmap": (
        re.compile(
            r"Studio roadmap read unavailable "
            r"category=(?:deadline|protocol|auth|not_installed|rate_limited|http"
            r"|storage|os) revision=(?:head|main|release)\Z"
        ),
        re.compile(
            r"Studio document listing unavailable "
            r"category=(?:deadline|protocol|auth|not_installed|rate_limited|http"
            r"|storage|os)\Z"
        ),
    ),
    "ishiban.studio_execplan": (
        re.compile(
            r"Studio plan lookup unavailable "
            r"category=(?:deadline|protocol|auth|not_installed|rate_limited|http"
            r"|storage|os)\Z"
        ),
    ),
    "ishiban.collector_roadmaps": (
        re.compile(r"Roadmap repository discovery (?:degraded|unavailable)\.\Z"),
        re.compile(r"Roadmap export unavailable; retrying next pass\.\Z"),
        re.compile(
            r"Roadmap (?:check|discovery) unavailable "
            r"category=(?:deadline|protocol|auth|not_installed|rate_limited|http"
            r"|storage|os); retrying next pass\.\Z"
        ),
    ),
    "ishiban.roadmap_exporter": (
        re.compile(r"Roadmap exporter unavailable category=unreadable\Z"),
        re.compile(
            r"Roadmap export rejected "
            r"category=(?:deadline|os|oversized|stream|signal|exit|format|table_width) "
            r"outcome=(?:final|transient) exit_code=(?:None|-?[0-9]{1,3})\Z"
        ),
    ),
    "ishiban.board_api": (
        re.compile(
            r"operation=session_binding\.owners category=storage_unavailable "
            r"surface=(?:snapshot|session|export|events) "
            r"batch_size=[0-9]{1,19} workspace_tag=[0-9a-f]{16}"
        ),
    ),
    "ishiban.session_reads": (
        re.compile(
            r"operation=(?:session_binding\.owner|batch_activity\.projection|session_activity"
            rf"|agent\.projection|session_history|turn_evidence) {_STORAGE}{_READ_TAGS}"
        ),
        re.compile(r"operation=session_history category=deadline" + _READ_TAGS),
        re.compile(
            rf"operation=session_read (?:{_STORAGE}|{_TIMEOUT}"
            r"|category=(?:cli|protocol))"
            r" provider_tag=[0-9a-f]{16}" + _READ_TAGS
        ),
    ),
    "ishiban.collector": (
        PARTIAL_PUBLICATION,
        SOURCE_REFRESH,
        re.compile(
            r"operation=source\.refresh category=unavailable provider_tag=[0-9a-f]{16} "
            r"error_class=[A-Za-z_][A-Za-z0-9_]{0,63}\Z"
        ),
        re.compile(
            r"operation=source\.refresh category=deferrals "
            r"provider_tag=[0-9a-f]{16} total=[1-9][0-9]{0,9}\Z"
        ),
    ),
    "ishiban.observer_diagnostics": (
        OBSERVER_DIAGNOSTIC,
        OBSERVER_FAILURE,
        re.compile(OBSERVER_DIAGNOSTIC.pattern + _PEER_TAG, re.DOTALL),
        re.compile(OBSERVER_FAILURE.pattern + _PEER_TAG),
    ),
    "ishiban.observer_backoff": (
        OBSERVER_REFUSAL,
        re.compile(OBSERVER_REFUSAL.pattern + _PEER_TAG),
    ),
}
