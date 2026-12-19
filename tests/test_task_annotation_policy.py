"""Check pure task-annotation validation and planning without persistence."""

import ast
import pathlib

import pytest

from ishiban.task_annotation_policy import (
    MAX_NOTE_CHARS,
    TASK_STATUSES,
    TaskAnnotationCapacityError,
    TaskAnnotationDelete,
    TaskAnnotationEdit,
    TaskAnnotationReject,
    TaskAnnotationRejectionReason,
    TaskAnnotationUpsert,
    plan_task_annotation,
    validate_task_annotation,
)

_POLICY_PATH = (
    pathlib.Path(__file__).parents[1] / "ishiban" / "task_annotation_policy.py"
)
_APP_PATH = pathlib.Path(__file__).parents[1] / "ishiban" / "task_annotations_app.py"


def test_policy_module_imports_no_persistence_or_web_framework() -> None:
    """The policy module stays independent of SQLAlchemy, msgspec, Falcon and SQLite."""
    tree = ast.parse(_POLICY_PATH.read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    }
    forbidden = ("sqlalchemy", "msgspec", "falcon", "sqlite")
    assert not [name for name in imported if name.startswith(forbidden)], (
        "Domain policy must not import persistence or web framework modules."
    )


def test_capacity_error_is_policy_owned_and_app_imports_no_storage_runtime() -> None:
    """The application use case relies on the policy capacity contract only."""
    assert TaskAnnotationCapacityError.__module__ == "ishiban.task_annotation_policy", (
        "Capacity rejection must belong to the pure annotation policy."
    )
    tree = ast.parse(_APP_PATH.read_text(encoding="utf-8"))
    runtime_modules = {
        node.module or "" for node in tree.body if isinstance(node, ast.ImportFrom)
    }
    assert not [
        name for name in runtime_modules if name.startswith("ishiban.storage")
    ], "The application use case must keep persistence imports type-only."


def test_partial_status_edit_preserves_stored_note() -> None:
    """A status-only edit keeps the saved note and trims a newly supplied note."""
    plan = plan_task_annotation(
        "task-1",
        stored_status=None,
        stored_note="Saved note",
        edit=TaskAnnotationEdit(status="blocked"),
    )
    assert plan == TaskAnnotationUpsert(
        task_id="task-1", status="blocked", note="Saved note"
    ), "A status-only edit must keep the stored note."


def test_note_edit_preserves_stored_status_and_trims_note() -> None:
    """A note-only edit keeps the stored status while normalizing whitespace."""
    plan = plan_task_annotation(
        "task-1",
        stored_status="prioritized",
        stored_note="Old",
        edit=TaskAnnotationEdit(note="  New note  "),
    )
    assert plan == TaskAnnotationUpsert(
        task_id="task-1", status="prioritized", note="New note"
    ), "A note-only edit must keep the stored status and trim the note."


def test_explicit_clear_plans_deletion() -> None:
    """Clearing both fields after the edit plans row deletion."""
    plan = plan_task_annotation(
        "task-1",
        stored_status="blocked",
        stored_note="Saved note",
        edit=TaskAnnotationEdit(status=None, note="   "),
    )
    assert plan == TaskAnnotationDelete(task_id="task-1"), (
        "Clearing both fields must plan deletion."
    )


@pytest.mark.parametrize(
    "case",
    [
        ("task-1", None, "", TaskAnnotationEdit(), "no_fields"),
        ("", None, "", TaskAnnotationEdit(note="x"), "invalid_task_id"),
        (
            "task-1",
            None,
            "",
            TaskAnnotationEdit(status="urgent"),
            "invalid_status",
        ),
        (
            "task-1",
            None,
            "",
            TaskAnnotationEdit(note="a" * (MAX_NOTE_CHARS + 1)),
            "invalid_note",
        ),
        (
            "task-1",
            "invalid",
            "",
            TaskAnnotationEdit(note="x"),
            "invalid_status",
        ),
        (
            "task-1",
            None,
            "bad\0note",
            TaskAnnotationEdit(status="blocked"),
            "invalid_note",
        ),
    ],
)
def test_invalid_edits_return_typed_rejections(
    case: tuple[
        str, str | None, str, TaskAnnotationEdit, TaskAnnotationRejectionReason
    ],
) -> None:
    """Invalid identifiers, fields, and empty edits return stable rejection reasons."""
    task_id, stored_status, stored_note, edit, reason = case
    plan = plan_task_annotation(
        task_id,
        stored_status=stored_status,
        stored_note=stored_note,
        edit=edit,
    )
    assert plan == TaskAnnotationReject(reason), (
        "Invalid edits must return their typed rejection reason."
    )


def test_validation_reports_normalized_fields_and_rejects_invalid_values() -> None:
    """The compatibility validator shares the same domain bounds."""
    assert validate_task_annotation("task-1", status="blocked", note="  trimmed  ") == (
        "task-1",
        "blocked",
        "trimmed",
    ), "The validator must return the validated status and trimmed note."
    with pytest.raises(ValueError, match="invalid_status"):
        validate_task_annotation("task-1", status="urgent", note="")
    assert frozenset({"blocked", "prioritized"}) == TASK_STATUSES, (
        "The policy status enumeration must stay bounded to the supported values."
    )
