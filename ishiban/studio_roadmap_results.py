"""Describe the outcome of a roadmap read without performing one.

``studio_roadmap`` returns a :class:`RoadmapRead` and logs a
:func:`failure_category`. ``studio_api`` maps the status to HTTP and sends the
document unchanged, so :func:`browser_document` is the wire format.
"""

import dataclasses as dc
import typing as typ

from sqlalchemy import exc as sa_exc

from ishiban.github_app_config import GitHubAppError
from ishiban.roadmap_resolution import default_documents

if typ.TYPE_CHECKING:
    from ishiban.roadmap_resolution import RoadmapSource


@dc.dataclass(frozen=True, slots=True)
class RoadmapRead:
    """What a read established, for example ``RoadmapRead("missing")``.

    ``unlinked`` means the workspace has no access to the repository. The HTTP
    adapter reports it exactly like ``missing``.
    """

    status: typ.Literal["found", "missing", "unlinked", "unavailable"]
    document: dict[str, object] = dc.field(default_factory=dict)


def browser_document(
    workspace: str, repository: str, source: RoadmapSource
) -> dict[str, object]:
    """Return the fields that the Roadmap page decodes for one source.

    Returns
    -------
    dict
        Repository, workspace, path, blob, Markdown, export and document names.
    """
    return {
        "repository": repository,
        "workspaceId": workspace,
        "path": source.path,
        "oid": source.blob_oid,
        "markdown": source.markdown,
        "export": source.export,
        "documents": None
        if source.documents is None
        else default_documents(source.documents),
    }


def failure_category(error: Exception) -> str:
    """Reduce a failure to a fixed label that carries no request detail.

    Returns
    -------
    str
        A GitHub category, or ``deadline``, ``storage``, ``os`` or ``protocol``.
    """
    match error:
        case GitHubAppError():
            return error.category
        case TimeoutError():
            return "deadline"
        case sa_exc.SQLAlchemyError():
            return "storage"
        case OSError():
            return "os"
        case _:
            return "protocol"
