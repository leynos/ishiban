"""Keep local prompt preferences separate from read-only Studio observations."""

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

    async def _handle(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Validate bounded requests and report failures without source contents.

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
            data = await self._execute(req, repo)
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

    # Falcon binds responders by name. All three share validation and errors.
    on_get = _handle
    on_post = _handle

    async def on_put(self, req: asgi.Request, resp: asgi.Response) -> None:
        """Save a local template or project under a revision precondition."""
        await self._handle(req, resp)

    async def _execute(self, req: asgi.Request, repo: str) -> dict[str, object]:
        """Run file operations and rendering off the API event loop.

        Returns
        -------
        dict
            The updated bank or a rendered prompt.

        Raises
        ------
        falcon.HTTPUnsupportedMediaType
            The request body is not JSON.
        """
        if req.method in {"PUT", "POST"}:
            if (req.content_type or "").partition(";")[0] != "application/json":
                raise falcon.HTTPUnsupportedMediaType
            body = await read_bounded_body(
                req, max_bytes=524288, error_message="Prompt request exceeds 512 KiB."
            )
            if req.method == "POST":
                return await asyncio.to_thread(
                    render, repo, msgspec.json.decode(body, type=Preview)
                )
            update = msgspec.json.decode(body, type=SaveTemplate | SaveProfile)
            return await asyncio.to_thread(save_bank, self._bank, repo, update)
        return await asyncio.to_thread(read_bank, self._bank, repo)
