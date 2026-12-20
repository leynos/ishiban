"""Check byte-exact source receipts across ingestion and duplicate replay."""

import json
import tempfile
from pathlib import Path

import msgspec
import pytest
import sqlalchemy as sa
from hypothesis import example, given, settings
from hypothesis import strategies as st
from storage_support import opened_store
from test_source_replay import _snapshot

from ishiban.storage.models import source_events


async def _receipt(raw: bytes) -> str:
    """Replay a single source position against a fresh journal for each example.

    Returns
    -------
    str
        The sole persisted payload, for example the original JSON whitespace.
    """
    with tempfile.TemporaryDirectory() as directory:
        async with opened_store(Path(directory)) as store:
            journal = store.journal("local")
            generation = await journal.begin_generation()
            event = _snapshot(1)
            first = await journal.ingest(event, generation, raw=raw)
            second = await journal.ingest(event, generation, raw=raw)
            assert second == first, "Duplicate replay returns the same receipt."
            assert await store.current_cursor() == first, "Do not advance the cursor."
            async with store._engine.connect() as connection:
                query = sa.select(source_events.c.payload_json).where(
                    source_events.c.stream_id == event.stream_id
                )
                return (await connection.execute(query)).scalar_one()


@pytest.mark.asyncio
@settings(max_examples=16, deadline=None)
@given(raw=st.binary())
@example(raw=b"")
@example(raw=b'{"provenanceBase64":"already reserved"}')
async def test_arbitrary_provenance_round_trips(raw: bytes) -> None:
    """Read opaque bytes from the reserved wrapper or use verbatim object text."""
    payload = await _receipt(raw)
    fields = msgspec.json.decode(payload, type=dict[str, object])
    if "provenanceBase64" in fields:
        decoded = msgspec.json.decode(payload, type=dict[str, bytes])
        assert decoded == {"provenanceBase64": raw}, "Wrap the entire opaque record."
    else:
        assert payload.encode() == raw, "Retain the exact incoming JSON bytes."


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@given(
    text=st.dictionaries(
        st.text().filter(lambda key: key != "provenanceBase64"), st.text(), max_size=8
    ).map(lambda fields: json.dumps(fields, ensure_ascii=False, indent=2) + "\n")
)
@example(text='{"type":"ready"}')
@example(text=' { "message": "café", "nested": {"provenanceBase64": true} }\n')
async def test_json_object_provenance_is_verbatim(text: str) -> None:
    """Re-encoding even an equivalent object would lose the source formatting."""
    assert await _receipt(text.encode()) == text, "Retain whitespace and UTF-8."
