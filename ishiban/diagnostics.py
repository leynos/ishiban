"""Own Ishiban's operator-diagnostic loggers and their level policy.

This module is the only place that imports :mod:`femtologging`. Every
Ishiban-owned diagnostic goes through the loggers acquired here; third-party
loggers (Uvicorn, Alembic, SQLAlchemy) stay on the standard :mod:`logging`
module, which this module never touches. The two systems coexist in one
process because their registries are separate, and the boundary keeps them
apart on purpose: Ishiban configures only its own ``ishiban.*`` loggers.

Ownership and reuse policy
--------------------------
- Call sites keep their existing module-level logger names, such as
  ``"ishiban.collector"`` or ``"ishiban.background_tasks"``, because those
  names are part of the ADR 0011 diagnostic contract. They acquire the logger
  through :func:`get_logger` so this module stays the one place that imports
  Femtologging.
- Level policy is explicit and per logger, because Femtologging loggers do not
  inherit a parent level. :func:`configure_levels` is the single place that
  encodes it.
- Handlers are installed only at an owning CLI boundary through
  :func:`owned_stderr_handler`, never on import. A library import must not
  start a worker thread or write to a stream.

Messages are final strings: Femtologging has no ``%``-style lazy formatting, so
call sites build the text first. Guard genuinely expensive context behind
``isEnabledFor``; today's messages are fixed labels, so none needs it.
"""

import contextlib
import hashlib
import re
import signal
import threading
import time
import typing as typ

import femtologging

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def increment_outcome(counts: dict[str, int], outcome: str) -> None:
    """Increment one predeclared observer or refresh counter.

    For example, an outcome already at the signed 32-bit limit stays there.

    """
    counts[outcome] = min(counts[outcome] + 1, 2_147_483_647)


def source_failure_category(error: Exception) -> str:
    """Classify transport failures without logging or exposing private text.

    Returns
    -------
    str
        For example, a socket timeout yields ``TimeoutError``.
    """
    category = type(error).__name__
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", category):
        return category
    return "Exception"


class LoggerSink(typ.Protocol):
    """The narrow logger surface an injected sink and a femto logger share.

    Call sites that accept an injected logger, such as ``seed_shared_defaults``,
    annotate it as ``LoggerSink`` so tests can pass a recording double without
    importing Femtologging. A ``Femtologging`` logger satisfies this protocol
    structurally, so production passes its module logger directly.
    """

    def warning(self, message: str, /) -> str | None:
        """Emit one warning-level record and return its rendering."""
        ...

    def info(self, message: str, /) -> str | None:
        """Emit one informational record and return its rendering."""
        ...


# The collector reconciliation and enrichment sweep summaries are cumulative
# and identity-free, so they are useful at INFO; every other logger reports
# warnings. Both preserve the levels the standard-library loggers used before
# adoption.
#
# Name every Ishiban logger here, whichever command reaches it. ``collect`` and
# ``serve`` both apply this policy. An unnamed logger keeps Femtologging's own
# default level; ``tests/test_diagnostics_ownership.py`` rejects one.
COLLECTOR = "ishiban.collector"
COLLECTOR_LEVEL = "INFO"
DEFAULT_LEVEL = "WARNING"
_INFO_LOGGERS = (
    COLLECTOR,
    "ishiban.activity_enrichment",
    "ishiban.collector_log",
    "ishiban.collector_roadmaps",
    "ishiban.stale_active_reconciler",
)
_WARNING_LOGGERS = (
    "ishiban.annotation_sse",
    "ishiban.background_schedule",
    "ishiban.background_state",
    "ishiban.background_tasks",
    "ishiban.board_api",
    "ishiban.cached_lody_reads",
    "ishiban.github_app_transport",
    "ishiban.github_pr",
    "ishiban.inspector_api",
    "ishiban.live_background_probe",
    "ishiban.observer_backoff",
    "ishiban.observer_diagnostics",
    "ishiban.pull_request_details",
    "ishiban.roadmap_exporter",
    "ishiban.roadmap_prompt_api",
    "ishiban.session_reads",
    "ishiban.session_recency_api",
    "ishiban.session_show",
    "ishiban.session_status",
    "ishiban.stale_active_scheduler",
    "ishiban.storage.activity_cache",
    "ishiban.storage.annotations",
    "ishiban.storage.database",
    "ishiban.storage.remote_cache",
    "ishiban.storage.remote_cache_roadmaps",
    "ishiban.studio_execplan",
    "ishiban.studio_github",
    "ishiban.studio_payloads",
    "ishiban.studio_roadmap",
    "ishiban.studio_service",
    "ishiban.task_annotations_api",
)
# 1,024 records is Femtologging's own default handler capacity. The queue is
# bounded on purpose: a saturated handler drops and counts rather than stalling
# the event loop.
_STDERR_CAPACITY = 1_024
_LAST_FLUSH_SECONDS = 5.0
_FLUSH_RETRY_SECONDS = 0.05


def known_logger_names() -> tuple[str, ...]:
    """Return every Ishiban logger name this module governs.

    Returns
    -------
    tuple of str
        The ``INFO`` and ``WARNING`` logger names, in policy order.

    Examples
    --------
    A test harness uses this to make every governed logger permissive without
    hard-coding the list::

        >>> "ishiban.collector" in known_logger_names()
        True
    """
    return (*_INFO_LOGGERS, *_WARNING_LOGGERS)


def get_logger(name: str) -> femtologging.FemtoLogger:
    """Return the process-wide logger registered under ``name``.

    Parameters
    ----------
    name : str
        A dotted Ishiban logger name, such as ``"ishiban.collector"``.

    Returns
    -------
    femtologging.FemtoLogger
        The shared logger for that name; repeated calls return the same
        object, so call sites may bind it at module level.

    Examples
    --------
    >>> get_logger("ishiban.collector") is get_logger("ishiban.collector")
    True
    """
    return femtologging.get_logger(name)


def configure_levels() -> None:
    """Apply Ishiban's per-logger level policy.

    Femtologging loggers keep their own level and never inherit a parent's, so
    the policy must name every Ishiban logger. A caller runs this at the owning
    CLI boundary, before installing a handler. Re-running it is harmless.
    """
    for name in _INFO_LOGGERS:
        get_logger(name).set_level(COLLECTOR_LEVEL)
    for name in _WARNING_LOGGERS:
        get_logger(name).set_level(DEFAULT_LEVEL)


def install_stderr_handler() -> femtologging.FemtoStreamHandler:
    """Attach a bounded stderr handler to the root logger and return it.

    Records propagate to ``root``, so one handler there serves every Ishiban
    logger. The queue is bounded: when it fills, Femtologging drops the record
    and counts it on the emitting logger's ``get_dropped()`` instead of blocking
    the caller, and its own drop warnings go straight to stderr rather than
    back through this handler.

    Returns
    -------
    femtologging.FemtoStreamHandler
        The installed handler, which the caller passes to :func:`shut_down`.

    Notes
    -----
    Install this once, at the CLI boundary, after :func:`configure_levels`.
    """
    handler = (
        femtologging.StreamHandlerBuilder
        .stderr()
        .with_capacity(_STDERR_CAPACITY)
        .build()
    )
    get_logger("root").add_handler(handler)
    return handler


def shut_down(handler: femtologging.FemtoStreamHandler) -> None:
    """Write the accepted diagnostics, then close ``handler``.

    One Femtologging flush gives up after two seconds, so repeat it while a
    slow reader catches up. Start no flush after five seconds. That flush and
    the close can add two seconds and one second, so this returns within about
    eight seconds. A stalled reader must not hang the process, and its remaining
    records are lost. For example, a pager that pauses for three seconds still
    receives every record.

    Parameters
    ----------
    handler : femtologging.FemtoStreamHandler
        The handler returned by :func:`install_stderr_handler`.
    """
    root = get_logger("root")
    deadline = time.monotonic() + _LAST_FLUSH_SECONDS
    try:
        while not root.flush_handlers():
            # A handler that fails at once must not turn this into a busy loop.
            time.sleep(_FLUSH_RETRY_SECONDS)
            # Check after the pause, so that no flush starts past the deadline.
            if time.monotonic() >= deadline:
                break
    finally:
        root.remove_handler(handler)
        handler.close()


@contextlib.contextmanager
def owned_stderr_handler() -> cabc.Iterator[None]:
    """Report diagnostics to standard error while one command runs.

    Apply the level policy, then flush and close the handler on every exit.
    For example, ``with owned_stderr_handler(): uvicorn.run(app)`` covers a
    failed startup, a normal return and SIGTERM.

    Uvicorn stops gracefully on SIGTERM and then sends the signal again. The
    default action would end the process before ``finally`` runs, so close the
    handler first and leave the signal to end the process with its own status.
    Leave an ignored signal, or another owner's handler, alone.

    Yields
    ------
    None
        Control while the command's records reach standard error.
    """
    configure_levels()
    handler = install_stderr_handler()
    is_owner = signal.getsignal(signal.SIGTERM) is signal.SIG_DFL

    def _close_then_stop(number: int, _frame: object) -> None:
        """Write the queued records before the default action ends the process."""
        # A second signal ends the process at once, even while this one waits.
        signal.signal(number, signal.SIG_DFL)
        shut_down(handler)
        signal.raise_signal(number)

    if is_owner:
        signal.signal(signal.SIGTERM, _close_then_stop)
    try:
        yield
    finally:
        if is_owner:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
        shut_down(handler)


def identity_tag(value: str) -> str:
    """Correlate conflicts without putting identifiers in the collector log.

    Returns
    -------
    str
        For example, even multiline input yields only 16 hexadecimal digits.
    """
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def report_source_transition(
    provider: str, state: str, *, logger: LoggerSink | None = None
) -> None:
    """Report a committed, validated peer phase to the collector.

    For example, the connecting record contains a pseudonymous provider
    tag and the phase name. The journal supplies no upstream diagnostic.
    """
    sink = get_logger(COLLECTOR) if logger is None else logger
    sink.info(
        "operation=source.health decision=independent "
        f"provider_tag={identity_tag(provider)} state={state}"
    )


type ReadOutcome = typ.Literal[
    "activity_cache.accepted",
    "activity_cache.stale_revision",
    "activity_cache.stale_generation",
    "session_binding.owners.snapshot",
    "session_binding.owners.session",
    "session_binding.owners.export",
    "session_binding.owners.events",
    "session_activity.http_503",
    "agent_projection.http_503",
    "batch_activity.failed_member",
    "session_read.unavailable",
    "session_read.stale",
    "session_read.deadline",
    "session_read.provider_unavailable",
    "provider_sweep.provider_unavailable",
    "provider_sweep.missing_generation",
    "session_history.unavailable",
    "session_history.deadline",
    "session_history.stale",
    "session_history.cache_hit",
    "session_history.cache_miss",
    "session_history.cache_evicted",
    "turn_evidence.unavailable",
    "turn_evidence.empty_scope",
    "turn_evidence.oversize",
    "turn_evidence.incomplete",
    "turn_evidence.ambiguous",
]

MAX_DIAGNOSTIC_COUNT = 2_147_483_647
_READ_COUNTS = dict.fromkeys(typ.get_args(ReadOutcome.__value__), 0)
_READ_LOCK = threading.Lock()


def record_read_outcome(label: ReadOutcome) -> None:
    """Count one adapter outcome, for example a rejected sidecar revision.

    Index an existing key before writing so even untyped callers cannot
    allocate counters for identities or exception text.
    """
    with _READ_LOCK:
        _READ_COUNTS[label] = min(MAX_DIAGNOSTIC_COUNT, _READ_COUNTS[label] + 1)


def read_outcome_counts() -> dict[str, int]:
    """Inspect read outcomes independently of the configured log level.

    Returns
    -------
    dict of str to int
        Process-local totals. For example, a deadline also counts towards
        unavailable reads. Changes to the returned copy cannot reset totals.
    """
    with _READ_LOCK:
        return _READ_COUNTS.copy()
