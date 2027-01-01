"""Check the prompt bank: its documents, revisions, storage port and limits."""

import concurrent.futures
import contextlib
import pathlib
import tempfile
import threading
import typing as typ
from unittest import mock

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from ishiban import roadmap_bank
from ishiban.roadmap_bank import SaveProfile, SaveTemplate, read_bank, save_bank
from ishiban.roadmap_documents import split_document
from ishiban.roadmap_examples import BUILTINS
from ishiban.roadmap_files import BankFiles

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_REPO = "team/tool"
_NOTES = "\nOperator notes.\n"
_NAMES = st.sampled_from(["Brief", "Plan 2"])
_SOURCES = st.sampled_from(["{{ task.number }}", "---\nfocus: x\n---\n{{ focus }}"])
_DOCUMENTS = st.none() | st.lists(st.sampled_from(["a.md", "b.md"]), max_size=3)
_OPTIONS = st.sampled_from(["", "focus: local\n", "gates:\n- make test\n"])


def _tree(root: pathlib.Path) -> dict[str, bytes]:
    """Capture every configuration file.

    Returns
    -------
    dict
        Relative paths and contents.
    """
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


class BankMachine(RuleBasedStateMachine):
    """Interleave saves from current and stale tabs with outside edits."""

    def __init__(self) -> None:
        """Seed a profile whose Markdown notes must survive every save."""
        super().__init__()
        self._cleanup = contextlib.ExitStack()
        self.root = pathlib.Path(
            self._cleanup.enter_context(tempfile.TemporaryDirectory())
        )
        self.store = BankFiles(self.root)
        self.store.write_profile(_REPO, f"---\ntemplate: Implement.md\n---\n{_NOTES}")
        self.bank = read_bank(self.store, _REPO)
        self.content = _tree(self.root)
        self.stale: list[str] = []

    def teardown(self) -> None:
        """Require that no save left a partial file, then remove the root."""
        with self._cleanup:
            names = list(_tree(self.root))
            assert all(name.endswith(".md") for name in names), "Clean up every write."

    @property
    def revision(self) -> str:
        """The newest revision that a tab has seen."""
        return str(self.bank["revision"])

    def _accept(self, update: SaveTemplate | SaveProfile) -> None:
        """Save from a current tab."""
        self._observe(save_bank(self.store, _REPO, update))

    def _observe(self, bank: dict[str, object]) -> None:
        """Adopt a new view and require its revision to follow the content."""
        before, content = self.revision, self.content
        self.bank, self.content = bank, _tree(self.root)
        assert (self.revision != before) == (self.content != content), (
            "A revision must change exactly when the content does."
        )
        self.stale = [old for old in {*self.stale, before} if old != self.revision]
        self.stale.sort()

    @rule(name=_NAMES, source=_SOURCES)
    def save_template(self, name: str, source: str) -> None:
        """Store a shared template from a current tab."""
        self._accept(SaveTemplate(self.revision, name, source))
        templates = typ.cast("dict[str, str]", self.bank["templates"])
        assert templates[name] == source, "Return the template as saved."

    @rule(documents=_DOCUMENTS, options=_OPTIONS)
    def save_profile(self, documents: list[str] | None, options: str) -> None:
        """Store project defaults from a current tab and keep the notes."""
        self._accept(SaveProfile(self.revision, "Implement", documents, options))
        expected = None if documents is None else list(dict.fromkeys(documents))
        assert self.bank["references"] == expected, "Keep an explicit empty list."
        assert self.bank["options"] == options, "Return the settings as saved."
        stored = self.store.profile(_REPO)
        assert stored is not None, "The profile must exist after a save."
        assert stored.endswith(f"---\n{_NOTES}"), "Preserve the Markdown body."

    @rule(source=_SOURCES)
    def edit_outside(self, source: str) -> None:
        """Another program changes a template between two reads."""
        self.store.write_template("Outside", source)
        self._observe(read_bank(self.store, _REPO))

    @precondition(lambda self: bool(self.stale))
    @rule(data=st.data(), is_template=st.booleans())
    def reject_stale(self, data: st.DataObject, *, is_template: bool) -> None:
        """Refuse an old tab without touching newer content."""
        old = data.draw(st.sampled_from(self.stale))
        before = _tree(self.root)
        update = (
            SaveTemplate(old, "Brief", "stale")
            if is_template
            else SaveProfile(old, "Implement", [], "")
        )
        with pytest.raises(roadmap_bank.StaleBankError):
            save_bank(self.store, _REPO, update)
        assert _tree(self.root) == before, "A rejected save must write nothing."

    @invariant()
    def saved_state_matches_a_fresh_read(self) -> None:
        """Match the response to a save with what the next page load sees."""
        assert read_bank(BankFiles(self.root), _REPO) == self.bank, (
            "A save must describe exactly what it stored."
        )


TestBankRevisions = BankMachine.TestCase
TestBankRevisions.settings = settings(max_examples=40, stateful_step_count=12)


class _MemoryBank:
    """Store documents in memory to show that the bank needs no filesystem."""

    def __init__(self) -> None:
        """Start empty and unlocked."""
        self.documents: dict[str, str] = {}
        self.profiles: dict[str, str] = {}
        self.is_locked = False

    @contextlib.contextmanager
    def exclusive(self) -> cabc.Iterator[None]:
        """Record that the caller holds the store.

        Yields
        ------
        None
            While the lock is held.
        """
        self.is_locked = True
        try:
            yield
        finally:
            self.is_locked = False

    def templates(self) -> list[tuple[str, str]]:
        """Return the stored templates.

        Returns
        -------
        list of tuple
            Names and sources.
        """
        assert self.is_locked, "Read under the lock."
        return list(self.documents.items())

    def profile(self, repository: str) -> str | None:
        """Return the stored profile.

        Returns
        -------
        str or None
            None before the first save.
        """
        assert self.is_locked, "Read under the lock."
        return self.profiles.get(repository)

    def write_template(self, name: str, source: str) -> None:
        """Store one template."""
        assert self.is_locked, "Check and write under one lock."
        self.documents[name] = source

    def write_profile(self, repository: str, source: str) -> None:
        """Store one profile."""
        assert self.is_locked, "Check and write under one lock."
        self.profiles[repository] = source


def test_read_bank_never_writes() -> None:
    """A bank query reads local documents even when writes are forbidden."""
    store = _MemoryBank()
    failure = AssertionError("A query attempted a write.")
    with (
        mock.patch.object(store, "write_template", side_effect=failure),
        mock.patch.object(store, "write_profile", side_effect=failure),
    ):
        assert read_bank(store, _REPO)["revision"], "Read the starter bank."


def test_bank_policy_runs_on_any_store() -> None:
    """The port carries the whole contract, including the lock."""
    store = _MemoryBank()
    first = read_bank(store, _REPO)
    update = SaveTemplate(str(first["revision"]), "Brief", "{{ task.number }}")
    saved = save_bank(store, _REPO, update)
    assert store.documents == {"Brief": "{{ task.number }}"}, "Write one document."
    assert read_bank(store, _REPO) == saved, "The save describes the stored bank."


def test_roots_do_not_share_a_lock(tmp_path: pathlib.Path) -> None:
    """Holding one operator root must not block another."""
    held, free = BankFiles(tmp_path / "a"), BankFiles(tmp_path / "b")
    with held.exclusive():
        assert read_bank(free, _REPO)["template"] == "Implement", (
            "A read of another root must not wait."
        )


@pytest.mark.parametrize("folder", ["templates", "projects"])
def test_linked_folder_is_refused(tmp_path: pathlib.Path, folder: str) -> None:
    """A folder link must not move the bank outside the chosen root."""
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / folder).symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic links"):
        read_bank(BankFiles(root), _REPO)


def test_file_limit_counts_bytes(tmp_path: pathlib.Path) -> None:
    """A file may hold exactly 64 KiB, however many characters that is."""
    templates = tmp_path / "templates"
    templates.mkdir()
    path = templates / "Large.md"
    path.write_text("é" * 32768, encoding="utf-8")
    names = [name for name, _ in BankFiles(tmp_path).templates()]
    assert names == ["Large"], "Accept a file at the limit."
    path.write_text("é" * 32768 + "x", encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds 64 KiB"):
        read_bank(BankFiles(tmp_path), _REPO)


def test_oversized_write_leaves_the_old_file(tmp_path: pathlib.Path) -> None:
    """A document that could not be read back must not be written."""
    store = BankFiles(tmp_path)
    store.write_template("Brief", "old")
    with pytest.raises(ValueError, match="exceeds 64 KiB"):
        store.write_template("Brief", "é" * 32769)
    assert _tree(tmp_path) == {"templates/Brief.md": b"old"}, "Keep the old content."


def test_directory_is_not_a_template(tmp_path: pathlib.Path) -> None:
    """A directory with a Markdown suffix is reported instead of skipped."""
    (tmp_path / "templates" / "Folder.md").mkdir(parents=True)
    with pytest.raises(ValueError, match="regular Markdown file"):
        read_bank(BankFiles(tmp_path), _REPO)


def test_save_cannot_exceed_the_bank_limit() -> None:
    """A template that the next read would refuse must not be stored."""
    store = _MemoryBank()
    room = 64 - len(BUILTINS)
    store.documents = {f"Brief {index}": "text" for index in range(room)}
    update = SaveTemplate(str(read_bank(store, _REPO)["revision"]), "Extra", "text")
    with pytest.raises(ValueError, match="at most 64 templates"):
        save_bank(store, _REPO, update)
    assert "Extra" not in store.documents, "Refuse the template before writing."


class _EditedDuringSave(BankFiles):
    """Files that another program edits after the save has checked them."""

    def write_profile(self, repository: str, source: str) -> None:
        """Let an external edit land just before the replacement."""
        super().write_profile(repository, "---\nfocus: external\n---\n")
        super().write_profile(repository, source)


def test_external_edit_during_a_save_is_replaced(tmp_path: pathlib.Path) -> None:
    """Hold the limit that ADR 0019 states: the lock covers only this worker."""
    store = _EditedDuringSave(tmp_path)
    revision = str(read_bank(store, _REPO)["revision"])
    saved = save_bank(store, _REPO, SaveProfile(revision, "Implement", None, "a: b"))
    stored = store.profile(_REPO)
    assert stored is not None, "The save must store a profile."
    assert "external" not in stored, "The save replaces the late edit completely."
    assert read_bank(store, _REPO) == saved, "The response describes the final file."


def test_concurrent_saves_share_one_revision(tmp_path: pathlib.Path) -> None:
    """Two clients loading one revision cannot both replace it."""
    store = BankFiles(tmp_path)
    revision = str(read_bank(store, _REPO)["revision"])
    start = threading.Barrier(2, timeout=10)

    def save_concurrently(name: str) -> str | None:
        """Submit one edit after both clients have loaded the bank.

        Returns
        -------
        str or None
            Saved name or None for a stale revision.
        """
        update = SaveTemplate(revision, name, "{{ task.number }}")
        start.wait()
        try:
            save_bank(store, _REPO, update)
        except roadmap_bank.StaleBankError:
            return None
        return name

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save_concurrently, ("Brief", "Plan")))
    assert results.count(None) == 1, "Reject exactly one stale update."
    assert {name for name, _ in store.templates()} == set(results) - {None}, (
        "Persist only the winning template."
    )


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


@pytest.mark.parametrize("header", ["skills: [", "no closing line", "a: &x 1\nb: *x"])
def test_broken_template_still_opens(tmp_path: pathlib.Path, header: str) -> None:
    """One invalid imported header must not lock the operator out of the bank."""
    files = BankFiles(tmp_path)
    closing = "" if header.startswith("no") else "\n---\n"
    files.write_template("Broken", f"---\n{header}{closing}")
    files.write_profile("a/b", "---\ntemplate: Broken.md\n---\n")
    bank = read_bank(files, "a/b")
    assert "Broken" in str(bank["templates"]), "Offer the source for repair."
    assert bank["documents"] == {
        "withFiles": "discovered",
        "withoutFiles": "template",
    }, "An unreadable header lists nothing."
