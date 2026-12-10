"""The reviewed Python modules that may travel in a release distribution.

This is a deliberate release manifest, not a discovery rule: adding a package
module requires adding it here so the archive inspector continues to reject
unreviewed Python files, including an accidental credentials module. The
distribution-contract test compares this set with the source tree.

It uses only the Python standard library so the release jobs can run it under
their pinned Python 3.14 without resolving third-party packages.
"""

PACKAGE_SOURCE_FILES = frozenset({
    "ishiban/__init__.py",
    "ishiban/activity_api.py",
    "ishiban/api.py",
    "ishiban/batch_activity_api.py",
    "ishiban/bounded_batch.py",
    "ishiban/cache_entries.py",
    "ishiban/cached_lody_reads.py",
    "ishiban/catalogue_framing.py",
    "ishiban/cli.py",
    "ishiban/collector.py",
    "ishiban/collector_catalogue.py",
    "ishiban/collector_defaults.py",
    "ishiban/collector_retry.py",
    "ishiban/collector_wiring.py",
    "ishiban/default_branch_cache.py",
    "ishiban/detail_pagination.py",
    "ishiban/domain.py",
    "ishiban/github_pr.py",
    "ishiban/github_query.py",
    "ishiban/github_translation.py",
    "ishiban/github_transport.py",
    "ishiban/inspector_api.py",
    "ishiban/interface_state.py",
    "ishiban/lazy_activity.py",
    "ishiban/lody.py",
    "ishiban/lody_process_cleanup.py",
    "ishiban/pr_identity.py",
    "ishiban/primary_pr.py",
    "ishiban/protocol.py",
    "ishiban/public_projection.py",
    "ishiban/pull_request_details.py",
    "ishiban/pure.py",
    "ishiban/request_body.py",
    "ishiban/runtime_evidence.py",
    "ishiban/session_agent.py",
    "ishiban/session_identity.py",
    "ishiban/session_recency_api.py",
    "ishiban/session_show.py",
    "ishiban/storage/__init__.py",
    "ishiban/storage/activity_cache.py",
    "ishiban/storage/activity_projection.py",
    "ishiban/storage/database.py",
    "ishiban/storage/journal_writer.py",
    "ishiban/storage/models.py",
    "ishiban/storage/projection_writer.py",
    "ishiban/storage/projections.py",
    "ishiban/storage/reader.py",
    "ishiban/storage/repository_default_store.py",
    "ishiban/storage/serialization.py",
    "ishiban/storage/session_events.py",
    "ishiban/storage/store.py",
    "ishiban/storage/writer.py",
    "ishiban/task_ownership.py",
    "ishiban/web_resources.py",
    "ishiban/workflow.py",
    "ishiban/workspace_state.py",
})
