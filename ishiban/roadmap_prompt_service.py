"""Run prompt-bank operations behind a transport-independent application port.

Falcon and MCP both use this service so repository validation, JSON validation,
revision checks and rendered output have one application-level contract.
"""

import msgspec

from ishiban.roadmap_bank import (
    BankStore,
    SaveProfile,
    SaveTemplate,
    read_bank,
    save_bank,
)
from ishiban.roadmap_render import Preview, render
from ishiban.studio_github import parse_repo_slug


class RoadmapPromptService:
    """Coordinate one workspace's local prompt-bank use cases.

    A handler should call these synchronous operations off its event loop. For
    example, ``await asyncio.to_thread(service.preview, repo, body)`` renders
    the same validated preview used by the HTTP adapter.
    """

    def __init__(self, store: BankStore | None, workspace_id: str) -> None:
        """Bind the local bank and workspace identity supplied by the caller."""
        self._store = store
        self.workspace_id = workspace_id

    def read(self, repository: str) -> dict[str, object]:
        """Read a repository's settings, for example ``leynos/statelet``.

        Returns
        -------
        dict
            The bank projection with its repository and workspace identity.
        """
        repo = _repository(repository)
        data = read_bank(self._bank, repo)
        return {"repository": repo, "workspaceId": self.workspace_id, **data}

    def preview(self, repository: str, body: bytes) -> dict[str, object]:
        """Render validated JSON without reading or writing the prompt bank.

        Returns
        -------
        dict
            The repository identity, workspace identity, prompt and branch.
        """
        repo = _repository(repository)
        preview = msgspec.json.decode(body, type=Preview)
        data = render(repo, preview)
        return {"repository": repo, "workspaceId": self.workspace_id, **data}

    def save(self, repository: str, body: bytes) -> dict[str, object]:
        """Conditionally save JSON from the latest bank revision.

        Returns
        -------
        dict
            The saved bank projection with repository and workspace identity.
        """
        repo = _repository(repository)
        update = msgspec.json.decode(body, type=SaveTemplate | SaveProfile)
        data = save_bank(self._bank, repo, update)
        return {"repository": repo, "workspaceId": self.workspace_id, **data}

    @property
    def _bank(self) -> BankStore:
        """Access the configured store, failing safely when unavailable.

        Returns
        -------
        BankStore
            The configured local prompt bank.

        Raises
        ------
        FileNotFoundError
            No local prompt bank is available.
        """
        if self._store is None:
            raise FileNotFoundError
        return self._store


def _repository(repository: str) -> str:
    """Canonicalize a repository before touching local files.

    Returns
    -------
    str
        The lowercase owner/name repository key.
    """
    return "/".join(parse_repo_slug(repository))
