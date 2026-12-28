"""Read one conditional page of GitHub events for a roadmap check."""

import dataclasses as dc
import http
import typing as typ

import msgspec

from ishiban.protocol import ProtocolError
from ishiban.roadmap_collection import Changes
from ishiban.studio_github import parse_repo_slug

if typ.TYPE_CHECKING:
    from ishiban.github_app_transport import GitHubAppTransport


class _Repository(msgspec.Struct):
    """Repository identity returned by the GitHub events endpoint."""

    name: str


class _Event(msgspec.Struct):
    """Ignore event payloads, which are neither evidence nor trusted refs."""

    id: str
    type: str
    repo: _Repository


def _push_ids(body: bytes, repository: str) -> tuple[str, ...]:
    """Decode one page of events and keep the pushes, newest first.

    Returns
    -------
    tuple of str
        Event identifiers, for example ``("9", "4")``.

    Raises
    ------
    ProtocolError
        If any event names another repository or has no identifier.
    """
    events = msgspec.json.decode(body, type=list[_Event])
    if any(event.repo.name.lower() != repository or not event.id for event in events):
        message = "Invalid repository event identity."
        raise ProtocolError(message)
    return tuple(event.id for event in events if event.type == "PushEvent")


@dc.dataclass(frozen=True, slots=True)
class RepositoryEvents:
    """Read the newest repository events with the configured installation."""

    transport: GitHubAppTransport

    async def changes(self, repository: str, validator: str | None) -> Changes | None:
        """Read one bounded page, rejecting events from other repositories.

        Returns
        -------
        Changes or None
            Push identifiers and a validator, or None for an unchanged page.

        Raises
        ------
        ProtocolError
            If the status contradicts the request.
        """
        owner, name = parse_repo_slug(repository)
        response = await self.transport.get_rest(
            owner, f"/repos/{owner}/{name}/events", etag=validator
        )
        if response.status_code == http.HTTPStatus.NOT_MODIFIED:
            return None
        if response.status_code != http.HTTPStatus.OK:
            message = "Unexpected repository event response."
            raise ProtocolError(message)
        return Changes(response.etag, _push_ids(response.body, repository))
