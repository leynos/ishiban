"""Check prompt size limits and failure records at the HTTP boundary."""

import logging
import os
import typing as typ
from unittest import mock

import msgspec
import pytest
import pytest_asyncio
from diagnostic_assertions import assert_warning_contract

from ishiban.api_routes import AppConfig
from tests.roadmap_prompt_support import prompt_client

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from falcon import testing

_URL = "/api/v1/roadmap-prompts?repo=team/tool"
_LOGGER = "ishiban.roadmap_prompt_api"
_PRIVATE = "template-body-sentinel"
_REQUEST = {
    "source": "{{ task.number }}",
    "options": "",
    "references": None,
    "task": {
        "number": "1.1.1",
        "text": "Ship",
        "block": "- [ ] 1.1.1 Ship",
        "path": "docs/roadmap.md",
        "checked": False,
        "sections": [],
    },
}


@pytest_asyncio.fixture
async def client(tmp_path: pathlib.Path) -> cabc.AsyncIterator[testing.ASGIConductor]:
    """Serve the prompt resource over an empty configuration root.

    Yields
    ------
    testing.ASGIConductor
        A client for one application lifespan.
    """
    async with prompt_client(tmp_path) as conductor:
        yield conductor


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "options"),
    [
        ("{{ focus }}{{ focus }}", f"focus: {'x' * 30_000}"),
        ("{% for item in skills %}{{ item }}{% endfor %}{{ focus }}", "focus: x"),
    ],
)
async def test_prompt_below_the_limit_renders(
    client: testing.ASGIConductor, source: str, options: str
) -> None:
    """The limit must not reject an ordinary long prompt."""
    body = {**_REQUEST, "source": f"---\nskills: [a]\n---\n{source}"}
    result = await client.post(_URL, json={**body, "options": options})
    assert result.status_code == 200, "Accept a prompt within the bound."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("character", "repeats"),
    [pytest.param("x", 5, id="ascii"), pytest.param("é", 5, id="multi-byte")],
)
async def test_rendered_prompt_limit_counts_bytes(
    client: testing.ASGIConductor, character: str, repeats: int
) -> None:
    """Output over 128 KiB is refused, even when it has fewer characters."""
    width = 30_000 if character == "x" else 15_000
    source = "{{ focus }}" * repeats
    assert len(character.encode()) * width * repeats > 131_072, "Exceed the bound."
    result = await client.post(
        _URL,
        json={**_REQUEST, "source": source, "options": f"focus: {character * width}"},
    )
    assert result.status_code == 400, "Refuse an oversized prompt."
    assert "exceeds 128 KiB" in result.json["description"], "Explain the limit."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"source": "é" * 32_769}, "up to 64 KiB"),
        ({"options": f"focus: {'é' * 16_384}"}, "under 32 KiB"),
    ],
)
async def test_input_limits_count_bytes(
    client: testing.ASGIConductor, change: dict[str, str], reason: str
) -> None:
    """Template and YAML limits apply to the encoded text."""
    result = await client.post(_URL, json={**_REQUEST, **change})
    assert result.status_code == 400, "Refuse oversized input."
    assert reason in result.json["description"], "Name the limit that applies."


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT"])
async def test_request_body_limit(client: testing.ASGIConductor, method: str) -> None:
    """Both body-carrying methods stop at 512 KiB before decoding."""
    result = await client.simulate_request(
        method,
        _URL,
        body=b" " * 524_289,
        headers={"Content-Type": "application/json"},
    )
    assert result.status_code == 413, "Refuse the body by size."
    assert result.json["description"] == "Prompt request exceeds 512 KiB.", (
        "Explain the request limit."
    )


@pytest.mark.asyncio
async def test_conflict_is_recorded_without_the_template(
    client: testing.ASGIConductor, caplog: pytest.LogCaptureFixture
) -> None:
    """A stale save leaves one fixed record."""
    update = {"type": "template", "revision": "old", "name": "Brief"}
    result = await client.put(_URL, json={**update, "source": _PRIVATE})
    assert result.status_code == 409, "Refuse a stale revision."
    message = "Roadmap prompt request rejected category=conflict"
    assert_warning_contract(
        caplog, [(_LOGGER, message)], secrets=[_PRIVATE, "team/tool"]
    )


@pytest.mark.asyncio
async def test_storage_failure_is_recorded_without_the_path(
    client: testing.ASGIConductor, caplog: pytest.LogCaptureFixture
) -> None:
    """An unreadable root returns 500 and names only the category."""
    with mock.patch(
        "ishiban.roadmap_prompt_api.read_bank", side_effect=PermissionError(_PRIVATE)
    ):
        result = await client.get(_URL)
    assert result.status_code == 500, "Report a local storage failure."
    message = "Roadmap prompt request rejected category=storage"
    assert_warning_contract(caplog, [(_LOGGER, message)], secrets=[_PRIVATE])


@pytest.mark.asyncio
async def test_invalid_preview_is_recorded_below_warning(
    client: testing.ASGIConductor, caplog: pytest.LogCaptureFixture
) -> None:
    """Unfinished templates are ordinary while the operator types."""
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await client.post(_URL, json={**_REQUEST, "source": f"{{% if %}}{_PRIVATE}"})
    records = [record for record in caplog.records if record.name == _LOGGER]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.INFO, "Roadmap prompt request rejected category=invalid")
    ], "Record one fixed category without the template."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("media_type", "status"),
    [
        ("Application/JSON; charset=utf-8", 200),
        ("application/json ;charset=utf-8", 200),
        ("text/plain", 415),
        ("application/json-patch+json", 415),
    ],
)
async def test_media_type_ignores_case_and_parameters(
    client: testing.ASGIConductor, media_type: str, status: int
) -> None:
    """HTTP media types are case-insensitive, and only JSON is accepted."""
    result = await client.post(
        _URL,
        body=msgspec.json.encode(_REQUEST),
        headers={"Content-Type": media_type},
    )
    assert result.status_code == status, "Accept every spelling of JSON alone."


@pytest.mark.asyncio
async def test_missing_configuration_directory_stops_only_the_bank(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The board starts and renders prompts, and the bank reports the outage."""
    unusable = {"XDG_CONFIG_HOME": "", "HOME": "relative"}
    config = AppConfig(cache_directory=tmp_path / "cache")
    with mock.patch.dict(os.environ, unusable):
        async with prompt_client(tmp_path, config) as client:
            bank = await client.get(_URL)
            rendered = await client.post(_URL, json=_REQUEST)
    assert bank.status_code == 500, "Say that saved settings are unavailable."
    assert rendered.json["prompt"] == "1.1.1\n", "Rendering needs no directory."
    message = "Roadmap prompt request rejected category=storage"
    assert_warning_contract(caplog, [(_LOGGER, message)], secrets=[str(tmp_path)])
