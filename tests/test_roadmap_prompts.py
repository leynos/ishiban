"""Exercise portable profiles, rendering and local configuration ownership."""

import pathlib
import re
import shlex
import tracemalloc
import typing as typ
from unittest import mock

import msgspec
import pytest
from falcon import testing
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban import roadmap_render
from ishiban.api import AppConfig, create_app
from ishiban.roadmap_bank import read_bank
from ishiban.roadmap_context import Task, facts
from ishiban.roadmap_documents import split_document
from ishiban.roadmap_files import BankFiles
from ishiban.roadmap_profile import check_bank
from ishiban.roadmap_render import Preview, _shell_quote, render
from ishiban.storage import Store
from tests.roadmap_prompt_support import prompt_client

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

_URL = "/api/v1/roadmap-prompts?repo=leynos/statelet"
_FACTS = {
    "number": "2.2.1",
    "text": "Annotate `mdtablefix` `ProcessBuffer` with the conventions-only baseline.",
    "path": "docs/roadmap.md",
    "block": "- [ ] 2.2.1. Annotate the baseline.",
    "checked": False,
    "sections": [
        {
            "number": "2",
            "title": "Runtime",
            "heading": "## 2. Runtime",
            "intro": "Phase notes.",
            "level": 2,
        }
    ],
}


@given(
    count=st.integers(min_value=0, max_value=66),
    size=st.integers(min_value=0, max_value=17_000),
)
def test_template_bank_enforces_file_count_and_total_bytes(
    count: int, size: int
) -> None:
    """The whole bank stays within both independent storage limits."""
    templates: dict[str, str] = {
        f"template-{index}": "x" * size for index in range(count)
    }
    is_excessive = count > 64 or count * size > 1024 * 1024
    if is_excessive:
        with pytest.raises(ValueError, match="64 templates"):
            check_bank(templates)
    else:
        check_bank(templates)


def test_template_source_rejects_symlink(tmp_path: pathlib.Path) -> None:
    """A template read never follows a link outside the configured bank."""
    source = tmp_path / "outside.md"
    source.write_text("private")
    bank = tmp_path / "bank"
    (bank / "templates").mkdir(parents=True)
    (bank / "templates" / "Link.md").symlink_to(source)
    with pytest.raises(ValueError, match="regular Markdown"):
        list(BankFiles(bank).templates())
    assert source.read_text() == "private", "A failed read must not change the target."


_INHERITED = {"source": "template", "fallback": "template"}


@pytest.mark.asyncio
async def test_statelet_render(
    tmp_path: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Use Statelet's project settings and the actual supplied template."""
    async with prompt_client(tmp_path) as client:
        bank = (await client.get(_URL)).json
        source = bank["templates"][bank["template"]]
        result = await client.post(
            _URL,
            json={
                "source": source,
                "options": bank["options"],
                "references": bank["references"],
                "task": _FACTS,
            },
        )
        assert result.status_code == 200, "The supplied Statelet template must render."
        prompt = result.json["prompt"]
        lines = prompt.splitlines()
        summary = [
            line
            for line in lines
            if line.startswith(("## ", "Load the ", "Use `lody", "- `docs/"))
        ]
        assert summary == snapshot, "Review the selected Statelet sections and filters."
        assert "## 2. Runtime\n\nPhase notes.\n\n- [ ] 2.2.1." in prompt, (
            "The phase and task must stay together."
        )
        assert result.json["branch"] == (
            "2-2-1-annotate-mdtablefix-processbuffer-with-conventions-only-baseline"
        ), "Use the same offline branch across renders."
        assert result.json["branch"] in prompt, "The prompt and CLI must agree."


@pytest.mark.asyncio
async def test_bank_persistence(tmp_path: pathlib.Path) -> None:
    """A new application sees the shared template and only its own profile."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'db'}", "w")
    await store.initialize()
    config = AppConfig(config_directory=tmp_path)
    async with testing.ASGIConductor(create_app(store, config)) as client:
        initial = (await client.get(_URL)).json
        template = {
            "type": "template",
            "revision": initial["revision"],
            "name": "Brief",
            "source": "---\nfocus: shared\n---\n{{ focus }} {{ task.number }}",
        }
        saved = await client.put(_URL, json=template)
        assert saved.status_code == 200, "A new template must persist."
        assert (await client.put(_URL, json=template)).status_code == 409, (
            "A stale tab must not overwrite a newer bank."
        )
        profile = {
            "type": "project",
            "revision": saved.json["revision"],
            "template": "Brief",
            "options": "focus: local",
            "references": ["docs/a.md", "docs/a.md"],
        }
        saved = await client.put(_URL, json=profile)
        assert saved.status_code == 200, "Save one project association."
    async with testing.ASGIConductor(create_app(store, config)) as client:
        own = (await client.get(_URL)).json
        other = (await client.get(_URL.replace("leynos/", "other/"))).json
        assert own["references"] == ["docs/a.md"], "Document sets survive restart."
        assert own["template"] == "Brief", "The association must persist."
        assert "Brief" in other["templates"], "Templates are reusable."
        assert other["template"] == "Implement", "Do not leak the project selection."
        assert other["references"] is None, "Other owners inherit their own defaults."
        inherited = await client.put(
            _URL, json={**profile, "revision": own["revision"], "references": None}
        )
        assert inherited.json["documents"] == _INHERITED, (
            "Remember explicit inheritance."
        )
        assert (await client.get(_URL)).json["documents"] == _INHERITED, (
            "Restore on reopen."
        )
        invalid = await client.put(
            _URL,
            json={**template, "name": "../bad", "revision": inherited.json["revision"]},
        )
        assert invalid.status_code == 400, "Names cannot address arbitrary paths."
    await store.close()


@pytest.mark.asyncio
async def test_preview_defaults_and_rejections(tmp_path: pathlib.Path) -> None:
    """Rendering reads plain data and rejects invalid grammar and aliases."""
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'db'}", "w")
    await store.initialize()
    async with testing.ASGIConductor(
        create_app(store, AppConfig(config_directory=tmp_path))
    ) as client:
        request = {
            "source": """---
defaults:
  colour: blue
  focus: shared
  references: [one, two]
---
{{ colour }} {{ focus }} {{ task.number }} {{ references |suffix('!')| sentence_join }}
""",
            "options": "focus: local\ntask: bogus",
            "references": None,
            "task": _FACTS,
        }
        preview = await client.post(_URL, json=request)
        assert preview.json["prompt"] == "blue local 2.2.1 one! and two!\n", (
            "Apply template, project, then source precedence."
        )
        for bad in (
            {"source": "{{ unknown }}"},
            {"source": "{% include 'other' %}"},
            {"source": "{% if %}"},
            {"options": "a: &x [1]\nb: *x"},
            {"options": "bad: ["},
            {"task": {**_FACTS, "number": "2.2.x"}},
        ):
            failed = await client.post(_URL, json={**request, **bad})
            assert failed.status_code == 400, (
                "Reject invalid input without a partial prompt."
            )
    assert not (tmp_path / "projects").exists(), "Preview never writes a profile."
    await store.close()


def _preview(source: str = "{{ branch }}", **changes: object) -> Preview:
    """Build a preview of the shared task with only the named changes.

    Returns
    -------
    Preview
        A request that renders its branch unless ``source`` says otherwise.
    """
    request = Preview(
        source=source,
        options="",
        references=None,
        task=msgspec.convert(_FACTS, type=Task),
    )
    return msgspec.structs.replace(request, **changes)


def test_operator_branch_replaces_the_generated_one() -> None:
    """The prompt and the response both carry the branch the operator typed."""
    rendered = render("team/project", _preview(branch="feature/2-2-1"))
    assert rendered == {"prompt": "feature/2-2-1\n", "branch": "feature/2-2-1"}, (
        "A typed branch must reach the template and the command."
    )


@pytest.mark.parametrize(
    "branch", ["a.b", "a@b", "@a", "a/@", "a.locked", "a-", "HEAD/a", "x" * 200]
)
def test_unusual_valid_branch_is_kept(branch: str) -> None:
    """Names that only resemble a refused form still reach the prompt."""
    rendered = render("team/project", _preview(branch=branch))
    assert rendered["branch"] == branch, "Keep every name that Git accepts."


@pytest.mark.parametrize(
    "branch",
    [
        *("two words", "a\nb", "a:b", "x" * 201),
        *("a..b", "a@{b", "a//b", "a/.b", "a.lock", "a.lock/b"),
        *("-a", "/a", ".a", "a/", "a.", "@", "HEAD"),
    ],
)
def test_unusable_branch_is_rejected(branch: str) -> None:
    """A name that Git refuses must not reach a copied prompt."""
    with pytest.raises(ValueError, match="branch name"):
        render("team/project", _preview(branch=branch))


@given(st.text(max_size=180))
def test_branch_is_stable(title: str) -> None:
    """Arbitrary Unicode and punctuation cannot lose the task identity."""
    task = Task("2.2.1", title, "", checked=False, path="roadmap.md", sections=[])
    branch = str(facts("team/project", task)["branch"])
    assert re.fullmatch(r"2-2-1(?:-[a-z0-9]+)*", branch), (
        "Use a safe branch slug including the number even for empty titles."
    )
    assert len(branch) <= 120, "Bound the branch length."
    assert branch == facts("team/project", task)["branch"], "Naming must be repeatable."


@pytest.mark.parametrize(
    "number", ["2", "2.2", "2.2.x", "2.2.1.", "", "1.1." + "1" * 61]
)
def test_invalid_task_number_is_rejected(number: str) -> None:
    """An anchor names the branch, so it must be a bounded task number."""
    task = msgspec.convert({**_FACTS, "number": number}, type=Task)
    with pytest.raises(ValueError, match="Invalid task number"):
        facts("team/project", task)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "{% if task.checked %}{{ branch | unknown }}{% endif %}", id="unused-branch"
        ),
        pytest.param("{{ branch | _concat }}", id="internal"),
    ],
)
def test_undocumented_filter_is_rejected(source: str) -> None:
    """A template must not hide a bad filter or call the renderer's own."""
    with pytest.raises(ValueError, match="documented template filters"):
        render("team/project", _preview(source))


@given(st.text(max_size=60))
def test_shell_quote_round_trips(text: str) -> None:
    """A quoted value is always one shell word with the original text."""
    assert shlex.split(_shell_quote(text)) == [text], "Keep the exact text."


def test_shell_quote_stops_before_exponential_growth() -> None:
    """Repeated quoting reaches the limit instead of exhausting memory."""
    source = "{{ note " + "| shq " * 40 + "}}"
    with pytest.raises(ValueError, match="too long"):
        render("team/project", _preview(source, options='note: "it\'s"'))


@pytest.mark.parametrize("size", [10_000, 500_000], ids=["total", "operand"])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param("{{ " + " ~ ".join(["task.block"] * 40) + " }}", id="output"),
        pytest.param(
            "{% if " + " ~ ".join(["task.block"] * 40) + " %}x{% endif %}",
            id="condition",
        ),
    ],
)
def test_concatenation_stops_before_building_oversized_text(
    source: str, size: int
) -> None:
    """Joining long facts must not allocate far more than a prompt can hold."""
    long = msgspec.convert({**_FACTS, "block": "x" * size}, type=Task)
    request = _preview(source, task=long)
    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="Concatenated text is too long"):
            render("team/project", request)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5_000_000, "Refuse the text without building all of it."


def test_concatenation_stops_before_evaluating_every_operand() -> None:
    """Filtered operands each allocate, so refuse the join part-way through."""
    calls = 0

    def _count(value: object) -> str:
        """Return the filtered text while counting evaluations.

        Returns
        -------
        str
            The unchanged text.
        """
        nonlocal calls
        calls += 1
        return str(value)

    long = msgspec.convert({**_FACTS, "block": "x" * 100_000}, type=Task)
    source = "{{ " + " ~ ".join(["(task.block | code)"] * 40) + " }}"
    with (
        mock.patch.dict(roadmap_render._FILTERS, code=_count),
        pytest.raises(ValueError, match="Concatenated text is too long"),
    ):
        render("team/project", _preview(source, task=long))
    assert calls == 2, "Stop at the first join that passes the limit."


@given(count=st.integers(min_value=2, max_value=600))
@settings(max_examples=20, deadline=None)
def test_concatenation_keeps_every_operand_in_order(count: int) -> None:
    """A long join must neither lose text nor exceed Python's nesting limit."""
    source = "{{ " + " ~ ".join(f"'{index},'" for index in range(count)) + " }}"
    rendered = render("team/project", _preview(source))
    expected = "".join(f"{index}," for index in range(count))
    assert rendered["prompt"] == f"{expected}\n", "Join every value in order."


def test_short_concatenation_keeps_its_text() -> None:
    """Joining converts each value to text, with or without a filter after it."""
    source = "{{ 'Plan ' ~ task.number ~ 1 }} {{ ('a' ~ branch) | shq }}"
    rendered = render("team/project", _preview(source, branch="b"))
    assert rendered["prompt"] == "Plan 2.2.11 'ab'\n", "Join values in order."


def test_document_header_ignores_line_endings() -> None:
    """A template saved on Windows has the same settings and body."""
    source = "---\nfocus: local\n---\n# Body\n"
    expected = ({"focus": "local"}, "# Body\n")
    assert split_document(source) == expected, "Separate the header."
    assert split_document(source.replace("\n", "\r\n")) == expected, "Treat CRLF as LF."


def test_unclosed_document_header_is_rejected() -> None:
    """A missing marker must not turn the whole body into settings."""
    with pytest.raises(ValueError, match="Close the YAML header"):
        split_document("---\nfocus: local\n# Body\n")


def test_weaver_profile(tmp_path: pathlib.Path) -> None:
    """The documented profile reuses the workflow and accepts discovered paths."""
    example = pathlib.Path(__file__).parents[1] / "docs/examples/weaver.proj.md"
    target = tmp_path / "projects/leynos/weaver.proj.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(example.read_bytes())
    repo = "leynos/weaver"
    settings = read_bank(BankFiles(tmp_path), repo)
    assert settings["template"] == "ExecPlan Prompt", "Use the shared workflow."
    assert settings["references"] is None, "Leave document selection open."
    templates = msgspec.convert(settings["templates"], type=dict[str, str])
    preview = Preview(
        templates["ExecPlan Prompt"],
        str(settings["options"]),
        ["docs/weaver-design.md"],
        msgspec.convert(_FACTS, type=Task),
    )
    prompt = str(render(repo, preview)["prompt"])
    for fragment in (
        "weaver repository",
        "daemon",
        "$hexagonal-architecture",
        "docs/weaver-design.md",
        "2.2.1",
    ):
        assert fragment in prompt, "Use the profile, task and discovered documents."


@pytest.mark.parametrize("header", ["skills: [", "no closing line", "a: &x 1\nb: *x"])
def test_broken_template_still_opens(tmp_path: pathlib.Path, header: str) -> None:
    """One invalid imported header must not lock the operator out of the bank."""
    files = BankFiles(tmp_path)
    closing = "" if header.startswith("no") else "\n---\n"
    files.write_template("Broken", f"---\n{header}{closing}")
    files.write_profile("a/b", "---\ntemplate: Broken.md\n---\n")
    bank = read_bank(files, "a/b")
    assert "Broken" in str(bank["templates"]), "Offer the source for repair."
    assert bank["documents"] == {"source": "discovered", "fallback": "template"}, (
        "An unreadable header lists nothing."
    )
