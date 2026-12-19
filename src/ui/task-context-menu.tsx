/** @file Wrap real task controls in a Radix right-click context menu. */
import * as ContextMenu from '@radix-ui/react-context-menu';
import {useState, type ReactElement} from 'react';
import type {TaskAnnotation, TaskStatus} from '../contracts';
import type {SessionFamily} from '../session-families';
import {parseTaskStatusValue, TASK_STATUS_OPTIONS} from './task-annotation-model';
import {TaskMenuOpenContext} from './task-tooltip';

interface TaskContextMenuProps {
  readonly family: SessionFamily;
  readonly annotation: TaskAnnotation | undefined;
  readonly onEditNote: (family: SessionFamily) => void;
  readonly onSetStatus: (family: SessionFamily, status: TaskStatus | null) => void;
  readonly onOpenInspector: (sessionId: string) => void;
  readonly children: ReactElement;
}

/** Render one Radix radio menu item with an accessible selection indicator. */
function StatusRadioItem({value, label}: {readonly value: string; readonly label: string}): ReactElement {
  return (
    <ContextMenu.RadioItem className="task-context-menu__item task-context-menu__radio" value={value}>
      <span aria-hidden="true" className="task-context-menu__indicator">
        <ContextMenu.ItemIndicator>✓</ContextMenu.ItemIndicator>
      </span>
      <span>{label}</span>
    </ContextMenu.RadioItem>
  );
}

/**
 * Attach a Radix right-click context menu to one task mark or list item.
 * @param props Task identity, current annotation, action handlers, and trigger child.
 * @returns The trigger element wrapped with an accessible context menu portal.
 * @example
 * <TaskContextMenu family={family} annotation={annotation} onEditNote={edit} onSetStatus={setStatus} onOpenInspector={open}>
 *   <button type="button">Task</button>
 * </TaskContextMenu>
 */
export function TaskContextMenu(props: TaskContextMenuProps): ReactElement {
  const {family, annotation, onEditNote, onSetStatus, onOpenInspector, children} = props;
  const currentStatus = annotation?.status ?? 'none';
  const hasNote = (annotation?.note.trim().length ?? 0) > 0;
  const [isMenuOpen, setIsMenuOpen] = useState(false);
  return (
    <ContextMenu.Root onOpenChange={setIsMenuOpen}>
      <TaskMenuOpenContext.Provider value={isMenuOpen}>
        <ContextMenu.Trigger
          asChild
          onKeyDown={(event) => {
            const isKeyboardMenu = event.key === 'ContextMenu' || (event.key === 'F10' && event.shiftKey);
            if (!isKeyboardMenu) return;
            event.preventDefault();
            const rect = event.currentTarget.getBoundingClientRect();
            event.currentTarget.dispatchEvent(
              new MouseEvent('contextmenu', {
                bubbles: true,
                cancelable: true,
                button: 2,
                clientX: rect.left + 4,
                clientY: rect.top + 4
              })
            );
          }}
        >
          {children}
        </ContextMenu.Trigger>
      </TaskMenuOpenContext.Provider>
      <ContextMenu.Portal>
        <ContextMenu.Content className="task-context-menu">
          <ContextMenu.Label className="task-context-menu__title">{family.context.title}</ContextMenu.Label>
          <ContextMenu.Item className="task-context-menu__item" onSelect={() => onEditNote(family)}>
            {hasNote ? 'Edit note…' : 'Add note…'}
          </ContextMenu.Item>
          <ContextMenu.Separator className="task-context-menu__separator" />
          <ContextMenu.Label className="task-context-menu__group">Status</ContextMenu.Label>
          <ContextMenu.RadioGroup
            value={currentStatus}
            onValueChange={(value) => onSetStatus(family, parseTaskStatusValue(value))}
          >
            <StatusRadioItem label="None" value="none" />
            {TASK_STATUS_OPTIONS.map((option) => (
              <StatusRadioItem key={option.value} label={option.label} value={option.value} />
            ))}
          </ContextMenu.RadioGroup>
          <ContextMenu.Separator className="task-context-menu__separator" />
          <ContextMenu.Item className="task-context-menu__item" onSelect={() => onOpenInspector(family.rootId)}>
            Inspect task
          </ContextMenu.Item>
        </ContextMenu.Content>
      </ContextMenu.Portal>
    </ContextMenu.Root>
  );
}
