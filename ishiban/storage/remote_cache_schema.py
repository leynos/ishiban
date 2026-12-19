"""Authoritative SQLite STRICT DDL for Ishiban's disposable remote cache.

This schema stores regenerable GitHub and Lody workspace catalogue data under
``$XDG_CACHE_HOME/ishiban/remote-cache.sqlite3`` (Capability 01 and shared
metadata tables from ``docs/studio-remote-cache-design.md`` section 4.2).
Deleting the cache loses no observation journal history or user annotations.
"""

SCHEMA_VERSION = 3

REMOTE_CACHE_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS cache_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_watermarks (
        resource_kind TEXT NOT NULL CHECK (
            resource_kind IN (
                'github_app_installations',
                'github_repositories',
                'github_issues_list',
                'github_issue_comments',
                'roadmap_discovery',
                'roadmap_blob',
                'lody_machines',
                'lody_agent_configs',
                'lody_agent_roles',
                'lody_projects',
                'lody_mcp_servers',
                'lody_session_history'
            )
        ),
        scope_key TEXT NOT NULL,
        etag TEXT,
        last_modified TEXT,
        remote_cursor TEXT,
        remote_watermark TEXT,
        fetched_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_status TEXT NOT NULL CHECK (
            last_status IN ('ok', 'not_modified', 'partial', 'error')
        ),
        last_error_category TEXT CHECK (
            last_error_category IS NULL OR last_error_category IN (
                'deadline',
                'protocol',
                'cli',
                'http',
                'auth',
                'not_installed',
                'rate_limited',
                'oversized',
                'tool_unavailable',
                'storage'
            )
        ),
        consecutive_failures INTEGER NOT NULL DEFAULT 0
            CHECK (consecutive_failures >= 0),
        retry_after_at TEXT,
        PRIMARY KEY (resource_kind, scope_key)
    ) STRICT
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_sync_watermarks_expiry
        ON sync_watermarks (resource_kind, expires_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS github_app_installations (
        github_host TEXT NOT NULL DEFAULT 'github.com',
        installation_id INTEGER NOT NULL CHECK (installation_id > 0),
        app_id INTEGER NOT NULL CHECK (app_id > 0),
        account_login TEXT NOT NULL,
        account_type TEXT NOT NULL CHECK (account_type IN ('User', 'Organization')),
        repository_selection TEXT NOT NULL
            CHECK (repository_selection IN ('all', 'selected')),
        permissions_json TEXT NOT NULL DEFAULT '{}',
        is_suspended INTEGER NOT NULL DEFAULT 0 CHECK (is_suspended IN (0, 1)),
        rest_remaining INTEGER CHECK (rest_remaining IS NULL OR rest_remaining >= 0),
        rest_reset_at TEXT,
        graphql_remaining INTEGER
            CHECK (graphql_remaining IS NULL OR graphql_remaining >= 0),
        graphql_reset_at TEXT,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (github_host, installation_id),
        UNIQUE (github_host, app_id, account_login)
    ) STRICT
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_github_app_installations_account
        ON github_app_installations (github_host, account_login)
    """,
    """
    CREATE TABLE IF NOT EXISTS github_repositories (
        github_host TEXT NOT NULL DEFAULT 'github.com',
        repository TEXT NOT NULL,
        github_repo_id INTEGER,
        installation_id INTEGER,
        access_status TEXT NOT NULL DEFAULT 'unknown' CHECK (
            access_status IN ('accessible', 'not_installed', 'suspended', 'unknown')
        ),
        default_branch TEXT,
        default_branch_oid TEXT,
        is_private INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
        has_issues INTEGER NOT NULL DEFAULT 1 CHECK (has_issues IN (0, 1)),
        fetched_at TEXT NOT NULL,
        last_accessed_at TEXT NOT NULL,
        PRIMARY KEY (github_host, repository),
        CHECK (access_status != 'accessible' OR installation_id IS NOT NULL),
        FOREIGN KEY (github_host, installation_id)
            REFERENCES github_app_installations (github_host, installation_id)
            ON DELETE RESTRICT
    ) STRICT
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_github_repositories_installation
        ON github_repositories (github_host, installation_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_repositories (
        workspace_id TEXT NOT NULL,
        github_host TEXT NOT NULL DEFAULT 'github.com',
        repository TEXT NOT NULL,
        linked_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, github_host, repository),
        FOREIGN KEY (github_host, repository)
            REFERENCES github_repositories (github_host, repository)
            ON DELETE CASCADE
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS github_issues (
        github_host TEXT NOT NULL DEFAULT 'github.com',
        repository TEXT NOT NULL,
        issue_number INTEGER NOT NULL CHECK (issue_number > 0),
        node_id TEXT NOT NULL,
        title TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('open', 'closed')),
        url TEXT NOT NULL,
        author_login TEXT,
        milestone_title TEXT,
        labels_json TEXT NOT NULL DEFAULT '[]',
        body_markdown TEXT NOT NULL,
        body_sha256 TEXT NOT NULL,
        is_body_truncated INTEGER NOT NULL DEFAULT 0
            CHECK (is_body_truncated IN (0, 1)),
        comment_count INTEGER NOT NULL DEFAULT 0 CHECK (comment_count >= 0),
        comments_synced_at TEXT,
        coderabbit_prompt_markdown TEXT,
        coderabbit_comment_id TEXT,
        roadmap_anchors_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        last_accessed_at TEXT NOT NULL,
        PRIMARY KEY (github_host, repository, issue_number),
        UNIQUE (github_host, node_id),
        CHECK (coderabbit_prompt_markdown IS NULL OR coderabbit_comment_id IS NOT NULL),
        FOREIGN KEY (github_host, repository)
            REFERENCES github_repositories (github_host, repository)
            ON DELETE CASCADE
    ) STRICT
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_github_issues_repo_state_updated
        ON github_issues (github_host, repository, state, updated_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_github_issues_lru
        ON github_issues (last_accessed_at ASC)
    """,
    """
    CREATE TABLE IF NOT EXISTS github_issue_comments (
        github_host TEXT NOT NULL DEFAULT 'github.com',
        comment_node_id TEXT NOT NULL,
        repository TEXT NOT NULL,
        issue_number INTEGER NOT NULL,
        author_login TEXT,
        body_markdown TEXT NOT NULL,
        is_body_truncated INTEGER NOT NULL DEFAULT 0
            CHECK (is_body_truncated IN (0, 1)),
        has_combined_agent_prompt INTEGER NOT NULL DEFAULT 0
            CHECK (has_combined_agent_prompt IN (0, 1)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (github_host, comment_node_id),
        FOREIGN KEY (github_host, repository, issue_number)
            REFERENCES github_issues (github_host, repository, issue_number)
            ON DELETE CASCADE
    ) STRICT
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_github_issue_comments_issue_order
        ON github_issue_comments (github_host, repository, issue_number, created_at ASC)
    """,
    """
    CREATE TABLE IF NOT EXISTS lody_machines (
        workspace_id TEXT NOT NULL,
        machine_id TEXT NOT NULL,
        name TEXT NOT NULL,
        online_status TEXT NOT NULL,
        can_use INTEGER NOT NULL CHECK (can_use IN (0, 1)),
        availability_json TEXT NOT NULL,
        capabilities_json TEXT NOT NULL,
        quota_json TEXT NOT NULL DEFAULT '[]',
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, machine_id)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS lody_agent_configs (
        workspace_id TEXT NOT NULL,
        agent_config_id TEXT NOT NULL,
        name TEXT NOT NULL,
        machine_id TEXT,
        cli_type TEXT NOT NULL,
        agent_type TEXT NOT NULL,
        run_config_json TEXT NOT NULL,
        availability_json TEXT NOT NULL,
        capability_status TEXT,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, agent_config_id)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS lody_agent_roles (
        workspace_id TEXT NOT NULL,
        role_id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        machine_id TEXT,
        machine_count INTEGER NOT NULL DEFAULT 0 CHECK (machine_count >= 0),
        agent_config_id TEXT,
        visibility TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK (revision >= 0),
        run_config_json TEXT NOT NULL,
        availability_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, role_id)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS lody_projects (
        workspace_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('local', 'github')),
        repo_full_name TEXT,
        machine_id TEXT,
        local_path TEXT,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, project_id)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS lody_mcp_servers (
        workspace_id TEXT NOT NULL,
        server_id TEXT NOT NULL,
        name TEXT NOT NULL,
        metadata_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, server_id)
    ) STRICT
    """,
    # One reusable roadmap per repository, valid only for the commit and
    # mapsplice binary named here. A NULL file_path records that neither
    # roadmap path exists at that commit.
    """
    CREATE TABLE IF NOT EXISTS roadmap_exports (
        github_host TEXT NOT NULL DEFAULT 'github.com',
        repository TEXT NOT NULL,
        commit_oid TEXT NOT NULL,
        exporter_sha256 TEXT NOT NULL,
        file_path TEXT CHECK (file_path IN ('docs/roadmap.md', 'roadmap.md')),
        blob_oid TEXT,
        raw_markdown TEXT,
        export_json TEXT,
        documents_json TEXT,
        cached_at TEXT NOT NULL,
        PRIMARY KEY (github_host, repository),
        CHECK ((file_path IS NULL) = (raw_markdown IS NULL)),
        CHECK ((file_path IS NULL) = (blob_oid IS NULL))
    ) STRICT
    """,
)
