"""Shared scripted-GitHub fixtures for pull-request lookup tests."""

import sys
import typing as typ

from test_pull_requests import enable_fake_gh, fake_gh

if typ.TYPE_CHECKING:
    import pathlib

    import pytest


def _fake_gh_source(log_path: pathlib.Path, responses: list[dict[str, typ.Any]]) -> str:
    """Build a gh stub that logs each GraphQL query and replays one response.

    Returns
    -------
    str
        Python source for a fake ``gh`` executable.
    """
    return "\n".join([
        f"#!{sys.executable}",
        "import json",
        "import pathlib",
        "import sys",
        f"log = pathlib.Path({str(log_path)!r})",
        f"responses = {responses!r}",
        "lines = log.read_text(encoding='utf-8').splitlines() if log.exists() else []",
        "query = json.load(sys.stdin)['query']",
        "lines.append(query)",
        "log.write_text('\\n'.join(lines) + '\\n', encoding='utf-8')",
        "print(json.dumps(responses[len(lines) - 1]))",
        "",
    ])


def install_scripted_queries(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    responses: list[dict[str, typ.Any]],
) -> pathlib.Path:
    """Install a fake gh returning the supplied responses in order.

    Returns
    -------
    pathlib.Path
        The query log written by the fake executable.
    """
    log_path = tmp_path / "queries.jsonl"
    executable = fake_gh(tmp_path, _fake_gh_source(log_path, responses))
    enable_fake_gh(monkeypatch, executable.parent)
    return log_path


def assert_default_branch_query_cache(queries: list[str]) -> None:
    """Assert a fresh repository queries its default once and then reuses it."""
    assert queries[0].count("defaultBranchRef{name}") == 1, (
        "Multiple PRs in the same repository must query defaultBranchRef once."
    )
    assert "defaultBranchRef" not in queries[1], (
        "Cached repositories must omit defaultBranchRef from subsequent queries."
    )
