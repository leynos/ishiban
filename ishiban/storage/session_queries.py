"""Bind read-only session queries and a separate native publication command.

Both use the same workspace-bound store and translate operational failures at
the adapter boundary. Only collector composition requests the command.
"""

import typing as typ

from ishiban.session_read_ports import SessionQueries
from ishiban.storage.collector_boundary import storage_call

if typ.TYPE_CHECKING:
    from ishiban import domain, session_registry
    from ishiban.session_read_ports import PublishNative
    from ishiban.storage.store import Store


def session_queries(store: Store) -> SessionQueries:
    """Expose only the local facts required for a session read.

    Returns
    -------
    SessionQueries
        For example, a peer generation comes from its upstream workspace.
    """

    async def generation(owner: session_registry.ExternalSessionRef) -> int | None:
        """Read the owner's current connection.

        Returns
        -------
        int or None
            For example, an unattached peer has no generation.
        """
        journal = store.journal(
            owner.provider_instance, upstream_workspace=owner.upstream_workspace
        )
        return await storage_call(journal.current_generation())

    async def projection(session_id: str) -> dict[str, object] | None:
        """Read the current execution evidence.

        Returns
        -------
        dict or None
            For example, an unknown public session has no projection.
        """
        return await storage_call(store.session_projection(session_id))

    return SessionQueries(
        workspace_id=store.workspace_id,
        owner=lambda session_id: storage_call(store.registry.owner(session_id)),
        generation=generation,
        projection=projection,
        sweep_entries=lambda providers: storage_call(
            store.registry.sweep_entries(providers)
        ),
    )


def native_publisher(store: Store) -> PublishNative:
    """Bind native membership publication independently of session queries.

    Returns
    -------
    PublishNative
        For example, collector wiring supplies this command to peer sweeps.
    """

    async def publish(
        owner: session_registry.ExternalSessionRef,
        update: domain.NativeUpdate,
        generation: int,
    ) -> domain.NativeCommit | None:
        """Publish under the owner's transaction fence.

        Returns
        -------
        domain.NativeCommit or None
            For example, a superseded generation cannot commit.
        """
        journal = store.journal(
            owner.provider_instance, upstream_workspace=owner.upstream_workspace
        )
        return await storage_call(journal.native_provenance(update, generation))

    return publish
