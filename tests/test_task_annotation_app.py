"""Check task-annotation commits through the narrow application ports."""

import pytest

from ishiban import task_annotations_app
from ishiban.task_annotation_policy import TaskAnnotationEdit


class _FakeAnnotations:
    """Record annotation saves without SQLAlchemy or a real sidecar."""

    def __init__(self) -> None:
        """Start with an empty annotation save log."""
        self.saved: list[tuple[str, TaskAnnotationEdit]] = []

    async def save(
        self, task_id: str, edit: TaskAnnotationEdit
    ) -> tuple[dict[str, object] | None, int]:
        """Return a committed record using only the narrow save port.

        Returns
        -------
        tuple[dict[str, object] or None, int]
            The fake public record and revision.
        """
        self.saved.append((task_id, edit))
        note = edit.get("note", "")
        if not note:
            return None, 1
        return {
            "status": edit.get("status"),
            "note": note,
            "updatedAt": "2026-12-19T00:00:00Z",
            "revision": 1,
        }, 1


class _FakeRepository:
    """Provide task existence, workspace identity and annotation saves."""

    def __init__(self, *, has_task: bool = True) -> None:
        """Bind a workspace and configure whether the task exists."""
        self.workspace_id = "workspace-1"
        self.annotations = _FakeAnnotations()
        self._has_task = has_task

    async def session_projection(self, session_id: str) -> object | None:
        """Report whether the requested task identity exists.

        Returns
        -------
        object or None
            A projection marker when the task exists, otherwise ``None``.
        """
        _ = session_id
        return {"sessionId": "task-1"} if self._has_task else None


class _FakePublisher:
    """Record committed publication requests without an SSE transport."""

    def __init__(self) -> None:
        """Start with no published annotation changes."""
        self.published: list[dict[str, object]] = []

    def publish_committed(
        self,
        *,
        workspace_id: str,
        task_id: str,
        annotation: dict[str, object] | None,
        revision: int,
    ) -> None:
        """Retain one published committed annotation payload."""
        self.published.append({
            "workspace_id": workspace_id,
            "task_id": task_id,
            "annotation": annotation,
            "revision": revision,
        })


@pytest.mark.asyncio
async def test_commit_uses_narrow_ports_and_publishes_the_committed_record() -> None:
    """A fake repository and publisher run the use case without adapters."""
    repository = _FakeRepository()
    publisher = _FakePublisher()
    edit = TaskAnnotationEdit(note="Saved note")

    saved, revision = await task_annotations_app.commit_task_annotation(
        repository,
        task_annotations_app.TaskAnnotationCoordinator(),
        publisher,
        task_annotations_app.TaskAnnotationCommand("task-1", edit),
    )

    expected = {
        "status": None,
        "note": "Saved note",
        "updatedAt": "2026-12-19T00:00:00Z",
        "revision": 1,
    }
    assert saved == expected, "The use case must return the saved public record."
    assert revision == 1, "The use case must return the committed revision."
    assert repository.annotations.saved == [("task-1", edit)], (
        "The narrow repository port must receive the task edit."
    )
    expected_publication = [
        {
            "workspace_id": "workspace-1",
            "task_id": "task-1",
            "annotation": expected,
            "revision": 1,
        }
    ]
    assert publisher.published == expected_publication, (
        "The publisher port must receive the committed fields and revision."
    )


@pytest.mark.asyncio
async def test_commit_rejects_a_missing_task_before_saving_or_publishing() -> None:
    """The checked precondition stops missing-task writes before side effects."""
    repository = _FakeRepository(has_task=False)
    publisher = _FakePublisher()

    with pytest.raises(task_annotations_app.TaskAnnotationNotFoundError):
        await task_annotations_app.commit_task_annotation(
            repository,
            task_annotations_app.TaskAnnotationCoordinator(),
            publisher,
            task_annotations_app.TaskAnnotationCommand(
                "task-1", TaskAnnotationEdit(note="Saved note")
            ),
        )

    assert not repository.annotations.saved, (
        "A missing task must not reach the annotation save port."
    )
    assert not publisher.published, (
        "A missing task must not publish an annotation change."
    )
