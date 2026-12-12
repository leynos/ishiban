"""Expose local process liveness and database readiness through Falcon."""

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    from falcon import asgi

    from ishiban.storage import Store


@dc.dataclass(slots=True)
class HealthResource:
    """Check database readiness when ``store`` is supplied, else process liveness."""

    store: Store | None = None

    async def on_get(self, _req: asgi.Request, resp: asgi.Response) -> None:
        """Return HTTP 200 only after the requested local health check succeeds."""
        if self.store is not None:
            await self.store.events(0, limit=1)
        resp.media = {"status": "ok"}
