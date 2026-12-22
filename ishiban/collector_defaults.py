"""Synchronize the collector's shared repository default-branch cache.

For example, ``seed_shared_defaults`` imports facts persisted by the collector
in another run, and ``persist_shared_defaults`` publishes this collector's
discoveries for the inspector to seed from.
"""

import dataclasses as dc
import enum
import typing as typ

from ishiban.default_branch_cache import repository_default
from ishiban.github_app_config import (
    CONFIG_FILENAME,
    DEFAULT_PEM_FILENAME,
    GitHubAppAuthError,
)
from ishiban.github_transport import build_github_app_transport
from ishiban.pr_identity import pr_repository
from ishiban.storage.collector_boundary import StorageUnavailableError, storage_call

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from ishiban.default_branch_cache import DefaultBranchCache, SharedDefaultBranchFact
    from ishiban.diagnostics import LoggerSink
    from ishiban.github_app_transport import GitHubAppTransport


class SharedDefaultsStatus(enum.StrEnum):
    """Outcome of one shared default-branch synchronization step."""

    OK = "ok"
    STORAGE = "storage"


def log_cache_outcomes(cache: DefaultBranchCache, *, logger: LoggerSink) -> None:
    """Emit one fixed-label, cumulative cache summary at the refresh boundary."""
    counts = cache.outcome_counts()
    logger.info(
        "operation=default_branch_cache "
        f"default_branch_cache.hit={counts['default_branch_cache.hit']} "
        f"default_branch_cache.miss={counts['default_branch_cache.miss']} "
        f"default_branch_cache.expired={counts['default_branch_cache.expired']} "
        f"default_branch_cache.evicted={counts['default_branch_cache.evicted']}"
    )


class SharedDefaultsStore(typ.Protocol):
    """Expose the shared default-branch reads and writes used here."""

    async def repository_defaults(self) -> dict[str, SharedDefaultBranchFact]:
        """Return unexpired shared default branches."""
        ...

    async def remember_repository_defaults(
        self, values: dict[str, SharedDefaultBranchFact]
    ) -> None:
        """Persist fresh branch facts and prune stale rows."""
        ...


async def seed_shared_defaults(
    store: SharedDefaultsStore,
    cache: DefaultBranchCache,
    *,
    logger: LoggerSink,
) -> SharedDefaultsStatus:
    """Seed the in-memory cache from facts persisted by the collector.

    Returns
    -------
    SharedDefaultsStatus
        ``storage`` when the shared store could not be read, else ``ok``.
    """
    try:
        persisted = await storage_call(store.repository_defaults())
    except StorageUnavailableError:
        logger.warning("Shared default branches unavailable category=storage")
        return SharedDefaultsStatus.STORAGE
    for repository, fact in persisted.items():
        cache.seed(repository, fact)
    return SharedDefaultsStatus.OK


async def persist_shared_defaults(
    store: SharedDefaultsStore,
    cache: DefaultBranchCache,
    *,
    logger: LoggerSink,
) -> SharedDefaultsStatus:
    """Publish this collector's fresh defaults for the inspector process.

    Returns
    -------
    SharedDefaultsStatus
        ``storage`` when the shared store could not be written, else ``ok``.
    """
    try:
        await storage_call(store.remember_repository_defaults(cache.facts()))
    except StorageUnavailableError:
        logger.warning("Shared default branches not saved category=storage")
        return SharedDefaultsStatus.STORAGE
    return SharedDefaultsStatus.OK


def build_collector_github_transport(
    config_directory: pathlib.Path,
    *,
    environ: cabc.Mapping[str, str] | None = None,
) -> GitHubAppTransport:
    """Validate GitHub App settings at ``collect`` startup or raise ``ValueError``.

    ``environ`` supplies the ``ISHIBAN_GITHUB_APP_*`` overrides and defaults to
    the process environment.

    Returns
    -------
    GitHubAppTransport
        Configured transport ready for collector PR batch lookups.

    Raises
    ------
    ValueError
        If ``config.toml``, ``ISHIBAN_GITHUB_APP_ID``, or the ``0600`` PEM key
        is missing or invalid.
    """
    try:
        return build_github_app_transport(config_directory, environ=environ)
    except GitHubAppAuthError as error:
        config_path = config_directory / CONFIG_FILENAME
        pem_path = config_directory / DEFAULT_PEM_FILENAME
        message = (
            f"{error} Configure [github_app] with app_id in {config_path} and "
            f"an owner-only private key at {pem_path} "
            f"(for example 'chmod 600 {pem_path}'), or pass --no-github to "
            "disable GitHub lookups."
        )
        raise ValueError(message) from error


@dc.dataclass(frozen=True, slots=True)
class SharedDefaultsSync:
    """Inputs for one explicit shared default-branch synchronization step."""

    store: SharedDefaultsStore
    cache: DefaultBranchCache
    urls: cabc.Iterable[str]
    enrich: cabc.Callable[[], cabc.Awaitable[None]] | None
    logger: LoggerSink

    async def run(self) -> SharedDefaultsStatus:
        """Seed, record uses, optionally enrich, and publish in one step.

        Returns
        -------
        SharedDefaultsStatus
            ``storage`` if either shared-store operation degraded, else ``ok``.
        """
        seed_status = await seed_shared_defaults(
            self.store, self.cache, logger=self.logger
        )
        record_default_uses(self.cache, self.urls)
        persist_status = SharedDefaultsStatus.OK
        if self.enrich is not None:
            await self.enrich()
            persist_status = await persist_shared_defaults(
                self.store, self.cache, logger=self.logger
            )
        return (
            SharedDefaultsStatus.STORAGE
            if SharedDefaultsStatus.STORAGE in {seed_status, persist_status}
            else SharedDefaultsStatus.OK
        )


def record_default_uses(
    cache: DefaultBranchCache,
    urls: cabc.Iterable[str],
) -> dict[str, str | None]:
    """Record one cache use per PR URL and return each resolved default.

    This explicit command step keeps recency changes out of the catalogue
    builders. A URL without a known repository maps to ``None``.

    Returns
    -------
    dict of str to str or None
        Repository default branch by PR URL, when one is cached.
    """
    defaults: dict[str, str | None] = {}
    for url in urls:
        repository = pr_repository(url)
        if repository is None:
            defaults[url] = None
            continue
        defaults[url] = cache.get(repository)
        cache.record_use(repository)
    return defaults


def resolved_defaults(
    cache: DefaultBranchCache,
    urls: cabc.Iterable[str],
) -> dict[str, str | None]:
    """Return each URL's fresh default without recording another use.

    Returns
    -------
    dict of str to str or None
        Repository default branch by PR URL, when one is cached.
    """
    return {url: repository_default(cache, url) for url in urls}
