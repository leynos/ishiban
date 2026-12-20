"""Check secondary snapshot identity validation before registry translation.

Drive the real journal, projection and checkpoint together. An invalid session
reference must leave the same stream position available for corrected evidence.
"""

import typing as typ

import msgspec
import pytest
from storage_support import opened_store
from test_source_replay import _snapshot

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outer", "embedded"),
    [
        pytest.param("different", "s1", id="mismatched"),
        pytest.param(None, None, id="absent"),
        pytest.param(None, "", id="empty-embedded"),
    ],
)
async def test_secondary_snapshot_rejects_invalid_identity(
    tmp_path: Path, outer: str | None, embedded: str | None
) -> None:
    """Reject malformed observations before binding or consuming their sequence."""
    valid = _snapshot(1)
    assert valid.session is not None, "The corrected snapshot must include a session."
    session = (
        None
        if embedded is None
        else msgspec.structs.replace(valid.session, session_id=embedded)
    )
    invalid = msgspec.structs.replace(valid, session_id=outer, session=session)
    async with opened_store(tmp_path) as store:
        local = store.journal("local")
        generation = await local.begin_generation()
        before = await store.snapshot()
        cursor = await store.current_cursor()
        with pytest.raises(
            ValueError,
            match=r"^Observation session identities must be present and agree\.$",
        ):
            await local.ingest(invalid, generation)
        assert await store.snapshot() == before, "Keep the projection unchanged."
        assert await store.current_cursor() == cursor, "Preserve the cursor."
        assert not await store.events(cursor), "Do not append invalid evidence."
        assert await local.checkpoint(valid.stream_id) is None, "No skip receipt."
        assert await local.ingest(valid, generation) > cursor, "Accept the repair."
