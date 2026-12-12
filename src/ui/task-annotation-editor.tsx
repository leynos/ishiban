/** @file Render editable persistent status and note controls inside the session inspector. */
import {useState, type ReactElement, type SyntheticEvent} from 'react';
import type {TaskAnnotation, TaskStatus} from '../contracts';
import {
  MAX_TASK_NOTE_CHARS,
  parseTaskStatusValue,
  type SaveTaskAnnotation,
  TASK_STATUS_OPTIONS,
  taskStatusLabel
} from './task-annotations';

interface TaskAnnotationEditorProps {
  readonly taskId: string;
  readonly annotation: TaskAnnotation | undefined;
  readonly isDemo: boolean;
  readonly onSave: SaveTaskAnnotation;
}

interface NoteDraftState {
  readonly syncedNote: string;
  readonly value: string;
  readonly isDirty: boolean;
}

/** Reconcile local draft note edits with external SSE annotation updates. */
function effectiveDraft(state: NoteDraftState, savedNote: string): string {
  if (state.syncedNote === savedNote) return state.value;
  return state.isDirty ? state.value : savedNote;
}

/** Render the extensible status selector for one inspected task. */
function StatusField({
  savedStatus,
  isSaving,
  onChange
}: {
  readonly savedStatus: TaskStatus | null;
  readonly isSaving: boolean;
  readonly onChange: (value: string) => void;
}): ReactElement {
  return (
    <div className="task-annotation-editor__field">
      <label htmlFor="inspector-task-status">Status</label>
      <select
        className="select select-bordered select-sm"
        disabled={isSaving}
        id="inspector-task-status"
        onChange={(event) => onChange(event.target.value)}
        value={savedStatus ?? 'none'}
      >
        <option value="none">None</option>
        {TASK_STATUS_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );
}

/** Render the editable note form and action buttons for one inspected task. */
function NoteFieldForm({
  noteValue,
  savedNote,
  isSaving,
  onChange,
  onSubmit,
  onClear
}: {
  readonly noteValue: string;
  readonly savedNote: string;
  readonly isSaving: boolean;
  readonly onChange: (value: string) => void;
  readonly onSubmit: (event: SyntheticEvent<HTMLFormElement>) => void;
  readonly onClear: () => void;
}): ReactElement {
  const hasUnsavedNote = noteValue.trim() !== savedNote.trim();
  const isSaveDisabled = isSaving || !hasUnsavedNote;
  return (
    <form className="task-annotation-editor__form" onSubmit={onSubmit}>
      <label htmlFor="inspector-task-note">Note</label>
      <textarea
        className="textarea textarea-bordered task-annotation-editor__textarea"
        disabled={isSaving}
        id="inspector-task-note"
        maxLength={MAX_TASK_NOTE_CHARS}
        onChange={(event) => onChange(event.target.value)}
        placeholder="Add a persistent note for this task…"
        rows={4}
        value={noteValue}
      />
      <div className="task-annotation-editor__actions">
        <button className="btn btn-primary btn-xs" disabled={isSaveDisabled} type="submit">
          {isSaving ? 'Saving…' : 'Save note'}
        </button>
        {savedNote.length > 0 ? (
          <button className="btn btn-ghost btn-xs" disabled={isSaving} onClick={onClear} type="button">
            Clear note
          </button>
        ) : null}
      </div>
    </form>
  );
}

/** Render transient feedback, demo guidance, and error alerts below the editor. */
function AnnotationFeedback({
  isDemo,
  feedback,
  error
}: {
  readonly isDemo: boolean;
  readonly feedback: string;
  readonly error: string;
}): ReactElement {
  return (
    <>
      {isDemo ? <p className="task-annotation__hint">Demo edits are kept locally in this tab.</p> : null}
      {feedback.length > 0 ? (
        <p className="task-annotation__status" role="status">
          {feedback}
        </p>
      ) : null}
      {error.length > 0 ? (
        <p className="task-annotation__error" role="alert">
          {error}
        </p>
      ) : null}
    </>
  );
}

/**
 * Display and edit one task's persistent status enumeration and note in the inspector.
 * @param props Task root ID, current annotation, demo mode flag, and persistence handler.
 * @returns An accessible inspector section with status select and note form.
 * @example
 * <TaskAnnotationEditor key={taskId} taskId={taskId} annotation={annotation} isDemo={false} onSave={save} />
 */
export function TaskAnnotationEditor(props: TaskAnnotationEditorProps): ReactElement {
  const {taskId, annotation, isDemo, onSave} = props;
  const savedStatus = annotation?.status ?? null;
  const savedNote = annotation?.note ?? '';
  const [draftState, setDraftState] = useState<NoteDraftState>({
    syncedNote: savedNote,
    value: savedNote,
    isDirty: false
  });
  const [isSaving, setIsSaving] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [saveError, setSaveError] = useState('');
  const noteValue = effectiveDraft(draftState, savedNote);

  const persistUpdate = async (
    nextStatus: TaskStatus | null,
    nextNote: string,
    savedMessage: string,
    field: 'status' | 'note'
  ): Promise<void> => {
    setIsSaving(true);
    setSaveError('');
    setFeedback('');
    try {
      const saved = await onSave(taskId, nextStatus, nextNote, field);
      const committedNote = saved?.note ?? '';
      setDraftState({syncedNote: committedNote, value: committedNote, isDirty: false});
      setFeedback(savedMessage);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : 'Could not save task annotation.');
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <section aria-labelledby="task-annotation-heading" className="inspector-section task-annotation-editor">
      <div className="task-annotation-editor__header">
        <h3 id="task-annotation-heading">Task status &amp; note</h3>
        {savedStatus === null ? null : (
          <span className={`task-status-badge task-status-badge--${savedStatus}`}>{taskStatusLabel(savedStatus)}</span>
        )}
      </div>
      <StatusField
        isSaving={isSaving}
        onChange={(rawValue) => {
          const nextStatus = parseTaskStatusValue(rawValue);
          const message = nextStatus === null ? 'Status cleared.' : `Marked as ${taskStatusLabel(nextStatus)}.`;
          void persistUpdate(nextStatus, noteValue, message, 'status');
        }}
        savedStatus={savedStatus}
      />
      <NoteFieldForm
        isSaving={isSaving}
        noteValue={noteValue}
        onChange={(value) => {
          setFeedback('');
          setDraftState({syncedNote: savedNote, value, isDirty: true});
        }}
        onClear={() => void persistUpdate(savedStatus, '', 'Note cleared.', 'note')}
        onSubmit={(event) => {
          event.preventDefault();
          const message = noteValue.trim().length > 0 ? 'Note saved.' : 'Note cleared.';
          void persistUpdate(savedStatus, noteValue, message, 'note');
        }}
        savedNote={savedNote}
      />
      <AnnotationFeedback error={saveError} feedback={feedback} isDemo={isDemo} />
    </section>
  );
}
