/** @file Share keyboard and button activation of Radix context menus across task surfaces. */
import * as ContextMenu from '@radix-ui/react-context-menu';
import type {ReactElement} from 'react';

/** Open the nearest Radix trigger at a control, for example an actions button.
 * @param control Control that anchors the menu.
 */
export function openContextMenu(control: HTMLElement) {
  const rect = control.getBoundingClientRect();
  control.dispatchEvent(
    new MouseEvent('contextmenu', {
      bubbles: true,
      cancelable: true,
      button: 2,
      clientX: rect.left + 4,
      clientY: rect.top + 4
    })
  );
}

/** Forward Shift+F10 and the menu key from a task control to its Radix menu.
 * @param children Focusable task control or row.
 * @returns The Radix trigger.
 */
export function TaskMenuTrigger({children}: {children: ReactElement}) {
  return (
    <ContextMenu.Trigger
      asChild
      onKeyDown={(event) => {
        const shortcut = event.key === 'F10' && event.shiftKey;
        if (event.key !== 'ContextMenu' && !shortcut) return;
        event.preventDefault();
        openContextMenu(event.target instanceof HTMLElement ? event.target : event.currentTarget);
      }}
    >
      {children}
    </ContextMenu.Trigger>
  );
}
