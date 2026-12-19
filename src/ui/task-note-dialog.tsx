/** @file Provide one shared Radix modal dialog for editing a task's persistent note. */
import * as Dialog from '@radix-ui/react-dialog';
import {useState, type ReactElement, type SyntheticEvent} from 'react';
import type {TaskAnnotation} from '../contracts';
import type {SessionFamily} from '../session-families';
import {MAX_TASK_NOTE_CHARS, type SaveTaskAnnotation} from './task-annotation-model';

interface TaskNoteBaseProps {
  readonly annotation: TaskAnnotation | undefined;
  readonly dialogId?: number | undefined;
  readonly taskId?: string | undefined;
  readonly isDemo: boolean;
  readonly onClose: (dialogId?: number) => void;
  readonly onSave: SaveTaskAnnotation;
}

interface TaskNoteDialogProps extends TaskNoteBaseProps {
  readonly family: SessionFamily | null;
}

interface TaskNoteFormProps extends TaskNoteBaseProps {
  readonly family: SessionFamily;
}

/** Render the save, clear, and cancel buttons at the bottom of the note dialog. */
function TaskNoteActions({
  hasSavedNote,
  isSaving,
  onClear
}: {
  readonly hasSavedNote: boolean;
  readonly isSaving: boolean;
  readonly onClear: () => void;
}): ReactElement {
  return (
    <div className="task-note-dialog__actions">
      <button className="btn btn-primary btn-sm" disabled={isSaving} type="submit">
        {isSaving ? 'Saving…' : 'Save note'}
      </button>
      {hasSavedNote ? (
        <button className="btn btn-ghost btn-sm" disabled={isSaving} onClick={onClear} type="button">
          Clear note
        </button>
      ) : null}
      <Dialog.Close asChild>
        <button className="btn btn-ghost btn-sm" disabled={isSaving} type="button">
          Cancel
        </button>
      </Dialog.Close>
    </div>
  );
}

/** Own draft note state for one opened task without mirroring props in an effect. */
function TaskNoteForm(props: TaskNoteFormProps): ReactElement {
  const {family, annotation, dialogId, taskId, isDemo, onClose, onSave} = props;
  const savedNote = annotation?.note ?? '';
  const currentStatus = annotation?.status ?? null;
  const [draft, setDraft] = useState(savedNote);
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState('');

  const persist = async (nextNote: string): Promise<void> => {
    setIsSaving(true);
    setSaveError('');
    try {
      await onSave(taskId ?? family.rootId, currentStatus, nextNote, 'note');
      onClose(dialogId);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : 'Could not save task note.');
    } finally {
      setIsSaving(false);
    }
  };

  const handleSubmit = (event: SyntheticEvent<HTMLFormElement>): void => {
    event.preventDefault();
    void persist(draft);
  };

  return (
    <form className="task-note-dialog__form" onSubmit={handleSubmit}>
      <label className="task-note-dialog__label" htmlFor="task-note-dialog-input">
        Note
      </label>
      <textarea
        className="textarea textarea-bordered task-note-dialog__textarea"
        disabled={isSaving}
        id="task-note-dialog-input"
        maxLength={MAX_TASK_NOTE_CHARS}
        onChange={(event) => setDraft(event.target.value)}
        placeholder="Record context, blockers, or follow-up details for this task…"
        rows={5}
        value={draft}
      />
      <div className="task-note-dialog__meta">
        <span>
          {draft.length} / {MAX_TASK_NOTE_CHARS} characters
        </span>
        {isDemo ? <span>Demo changes stay in this browser tab.</span> : null}
      </div>
      {saveError.length > 0 ? (
        <p className="task-annotation__error" role="alert">
          {saveError}
        </p>
      ) : null}
      <TaskNoteActions hasSavedNote={savedNote.length > 0} isSaving={isSaving} onClear={() => void persist('')} />
    </form>
  );
}

/**
 * Render the shared Radix modal dialog when a user edits a task note from the context menu.
 * @param props Active task family, existing annotation, demo flag, and save/close handlers.
 * @returns A modal Radix Dialog portal, or closed root when no task is being edited.
 * @example
 * <TaskNoteDialog family={active} annotation={annotation} isDemo={false} onClose={close} onSave={save} />
 */
export function TaskNoteDialog(props: TaskNoteDialogProps): ReactElement {
  const {family, annotation, isDemo, onClose, onSave} = props;
  return (
    <Dialog.Root
      open={family !== null}
      onOpenChange={(isOpen) => {
        if (!isOpen) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="task-note-dialog__overlay" />
        <Dialog.Content className="task-note-dialog__content">
          <Dialog.Title className="task-note-dialog__title">Task note</Dialog.Title>
          <Dialog.Description className="task-note-dialog__description">
            {family === null ? '' : family.context.title}
          </Dialog.Description>
          {family === null ? null : (
            <TaskNoteForm
              annotation={annotation}
              dialogId={props.dialogId}
              family={family}
              isDemo={isDemo}
              key={props.dialogId ?? props.taskId ?? family.rootId}
              onClose={onClose}
              onSave={onSave}
              taskId={props.taskId}
            />
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
