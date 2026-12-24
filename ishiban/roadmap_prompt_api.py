"""Serve the local prompt bank and prompt previews to the Roadmap page.

``RoadmapPrompts`` is the Falcon resource for ``/api/v1/roadmap-prompts``. GET
reads one repository's bank, PUT saves one document through ``roadmap_bank``
and POST renders a preview through ``roadmap_render`` without saving anything.
Each runs in a worker thread, because files and templates block. Invalid input
is a 400, a stale save a 409 and failed storage a 500. The resource is separate
from the read-only Studio routes in ``studio_api``.
"""

import asyncio
import logging
import typing as typ

import falcon
import msgspec
import yaml
from jinja2 import TemplateError

from ishiban.request_body import read_bounded_body
from ishiban.roadmap_bank import (
    SaveProfile,
    SaveTemplate,
    StaleBankError,
    read_bank,
    save_bank,
)
from ishiban.roadmap_files import BankFiles
from ishiban.roadmap_render import Preview, render
from ishiban.studio_github import parse_repo_slug

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from falcon import asgi


LOGGER = logging.getLogger(__name__)


class RoadmapPrompts:
    """Expose one local configuration resource, for example a profile GET."""

    def __init__(self, root: pathlib.Path | None, workspace: str) -> None:
        """Bind local files and responses to the configured worker.

        Without a root, only the bank is unavailable. Rendering still works.
        """
        self._files = None if root is None else BankFiles(root)
        self._workspace = workspace

    @property
    def _bank(self) -> BankFiles:
        """The operator's files, for example under ``~/.config/ishiban``.

        Raises
        ------
        FileNotFoundError
            No configuration directory could be resolved.
        """
        if self._files is None:
            raise FileNotFoundError
        return self._files

    async def on_get(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Read one repository's bank, for example ``?repo=leynos/statelet``."""
        await self._respond(req, resp, lambda repo: read_bank(self._bank, repo))

    async def on_post(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Render a preview without reading or writing the bank."""
        await self._submit(req, resp, _preview)

    async def on_put(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Save a local template or project under a revision precondition."""
        await self._submit(req, resp, self._save)

    def _save(self, repo: str, body: bytes) -> dict[str, object]:
        """Replace one document if the caller read its latest revision.

        Returns
        -------
        dict
            The bank as saved.
        """
        update = msgspec.json.decode(body, type=SaveTemplate | SaveProfile)
        return save_bank(self._bank, repo, update)

    async def _submit(
        self,
        req: asgi.Request,
        resp: asgi.Response,
        action: cabc.Callable[[str, bytes], dict[str, object]],
    ) -> None:
        """Run an action on a bounded JSON body, for example a preview request.

        Raises
        ------
        falcon.HTTPUnsupportedMediaType
            The request body is not JSON.
        """
        if (req.content_type or "").partition(";")[0] != "application/json":
            raise falcon.HTTPUnsupportedMediaType
        body = await read_bounded_body(
            req, max_bytes=524288, error_message="Prompt request exceeds 512 KiB."
        )
        await self._respond(req, resp, lambda repo: action(repo, body))

    async def _respond(
        self,
        req: asgi.Request,
        resp: asgi.Response,
        action: cabc.Callable[[str], dict[str, object]],
    ) -> None:
        """Run one action for the repository and report failures without sources.

        Raises
        ------
        falcon.HTTPBadRequest
            Invalid prompt input.
        falcon.HTTPConflict
            A newer profile or bank already exists.
        falcon.HTTPInternalServerError
            Local storage is unavailable.
        """
        resp.set_header("Cache-Control", "no-store")
        try:
            repo = "/".join(parse_repo_slug(req.get_param("repo") or ""))
            data = await asyncio.to_thread(action, repo)
        except StaleBankError as error:
            LOGGER.warning("Roadmap prompt request rejected category=conflict")
            raise falcon.HTTPConflict(
                description="Settings changed. Reload before saving."
            ) from error
        except OSError as error:
            LOGGER.warning("Roadmap prompt request rejected category=storage")
            raise falcon.HTTPInternalServerError(
                description="Cannot access roadmap settings."
            ) from error
        except (
            yaml.YAMLError,
            TemplateError,
            ValueError,
            TypeError,
            RecursionError,
            OverflowError,
        ) as error:
            # Half-typed templates fail here on every pause, so stay below WARNING.
            LOGGER.info("Roadmap prompt request rejected category=invalid")
            detail = (
                str(error)
                if type(error) is ValueError
                else "Check template syntax, variables and YAML types."
            )
            raise falcon.HTTPBadRequest(description=detail) from error
        resp.media = {"repository": repo, "workspaceId": self._workspace, **data}


def _preview(repo: str, body: bytes) -> dict[str, object]:
    """Render the submitted template and task without saving either.

    Returns
    -------
    dict
        The prompt and its branch.
    """
    return render(repo, msgspec.json.decode(body, type=Preview))
