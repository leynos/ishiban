"""Bounded ``gh`` GraphQL transport and response decoding for PR metadata.

For example, ``read_github_result(urls, known_defaults=defaults)`` sends one
bounded query and decodes its JSON without interpreting pull-request facts.
"""

import asyncio
import typing as typ

import msgspec

from ishiban.github_query import batch_fields
from ishiban.github_reviews import (
    GitHubReviewConnection,
    has_unpushed_coderabbit_review,
)
from ishiban.lody_process_cleanup import child
from ishiban.protocol import ProtocolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MAX_GITHUB_BYTES = 2_097_152


class GitHubPR(msgspec.Struct, rename="camel"):
    """Bounded classification and inspector fields read from a GitHub PR."""

    title: str
    state: str
    is_draft: bool
    base_ref_name: str | None = None
    head_ref_name: str | None = None
    is_cross_repository: bool | None = None
    merged_at: str | None = None
    head_ref_oid: str | None = None
    reviews: GitHubReviewConnection | None = None

    @property
    def has_coderabbit_review(self) -> bool:
        """Evaluate review evidence from this single GraphQL response.

        Returns
        -------
        bool
            Whether CodeRabbit reviewed the current head of this active PR.
        """
        return has_unpushed_coderabbit_review(
            pr_state=self.state, head_ref_oid=self.head_ref_oid, reviews=self.reviews
        )


class GitHubDefaultBranchRef(msgspec.Struct, rename="camel"):
    """Default branch ref read alongside one GitHub repository selection."""

    name: str | None = None


class GitHubRepository(msgspec.Struct, rename="camel"):
    """Bounded repository and PR fields returned for one GraphQL alias."""

    default_branch_ref: GitHubDefaultBranchRef | None = None
    pull_request: GitHubPR | None = None


class GitHubError(msgspec.Struct):
    """Retain an error marker while ignoring its potentially private fields."""


class GitHubResult(msgspec.Struct):
    """GraphQL data with optional failures; errors are never logged verbatim."""

    data: dict[str, GitHubRepository | None] | None = None
    errors: list[GitHubError] | None = None


async def read_github_result(
    urls: list[str],
    *,
    known_defaults: cabc.Mapping[str, str] | None = None,
) -> tuple[GitHubResult, int]:
    """Query one bounded batch and decode its JSON result.

    Returns
    -------
    tuple[GitHubResult, int]
        Decoded GraphQL data and the CLI exit status.

    Raises
    ------
    ProtocolError
        If required pipes are unavailable or the response exceeds its bound.
    """
    fields = batch_fields(urls, known_defaults=known_defaults)
    request = msgspec.json.encode({"query": "query {" + " ".join(fields) + "}"})
    async with (
        asyncio.timeout(45),
        child(("gh", "api", "graphql", "--input", "-")) as process,
    ):
        if process.stdin is None or process.stdout is None:
            message = "GitHub CLI pipes are unavailable."
            raise ProtocolError(message)
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
        chunks = bytearray()
        while block := await process.stdout.read(65_536):
            chunks.extend(block)
            if len(chunks) > MAX_GITHUB_BYTES:
                message = "GitHub response exceeds its bound."
                raise ProtocolError(message)
        output = bytes(chunks)
        returncode = await process.wait()
    return msgspec.json.decode(output, type=GitHubResult), returncode
