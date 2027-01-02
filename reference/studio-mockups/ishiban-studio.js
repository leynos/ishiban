/**
 * @file Shared behaviour for the static studio mockups.
 *
 * Each mockup loads this file as a classic script, so it works from `file:`
 * as well. Nothing here ships with Ishiban.
 */

/**
 * Quote one shell word literally; for example, `it's $(x)` runs nothing.
 * @param {string} text Any text, including new lines.
 * @returns {string} The text in single quotes.
 */
function shellQuote(text) {
  return `'${text.replaceAll("'", `'\\''`)}'`;
}

/**
 * Quote a word only when the shell could read it differently.
 * @param {string} text One argument.
 * @returns {string} For example, `main` stays as it is.
 */
function shellWord(text) {
  return /^[\w.,:/@%+=-]+$/.test(text) ? text : shellQuote(text);
}

/**
 * Show text that the clipboard refused, selected and ready to copy by hand.
 * @param {string} text What the operator wanted to copy.
 */
function offerManualCopy(text) {
  const dialog = document.createElement('dialog');
  dialog.className = 'copy-dialog';
  dialog.setAttribute('aria-labelledby', 'copy-dialog-title');
  dialog.innerHTML = `
    <form method="dialog">
      <h2 id="copy-dialog-title">Copy this text yourself</h2>
      <p>The browser did not allow the copy. Press Ctrl+C, or ⌘C on a Mac.</p>
      <textarea class="field-textarea" rows="8" readonly aria-label="Text to copy"></textarea>
      <button class="btn">Close</button>
    </form>`;
  const field = dialog.querySelector('textarea');
  field.value = text;
  // A closed dialog returns the focus to the button that opened it.
  dialog.addEventListener('close', () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  field.focus();
  field.select();
}

/**
 * Copy text, and confirm only what the browser has confirmed.
 * @param {string} text What to copy.
 * @param {string} success The message after a copy.
 * @param {(message: string) => void} notify Shows one message.
 */
async function copyText(text, success, notify) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // This also covers a page without the clipboard interface.
    notify('Copy failed. Copy the text yourself.');
    offerManualCopy(text);
    return;
  }
  notify(success);
}

/**
 * Describe a control so that its replacement can be found.
 * @param {Element} control The control that has the focus.
 * @returns {string | null} A selector, or null when nothing names the control.
 */
function controlSelector(control) {
  if (control.id) return `#${CSS.escape(control.id)}`;
  const name = Object.keys(control.dataset)[0];
  if (!name) return null;
  const attribute = name.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`);
  const own = `${control.localName}[data-${attribute}="${CSS.escape(control.dataset[name])}"]`;
  // The same target can be offered by several rows and panes.
  const row = control.parentElement?.closest('[data-anchor-el]');
  const pane = control.parentElement?.closest('[id]');
  return [
    pane && `#${CSS.escape(pane.id)}`,
    row && `[data-anchor-el="${CSS.escape(row.dataset.anchorEl)}"]`,
    own
  ]
    .filter(Boolean)
    .join(' ');
}

/**
 * Focus an element without scrolling to it.
 * @param {HTMLElement} target The element that receives the focus.
 */
function focusQuietly(target) {
  target.focus({preventScroll: true});
}

/**
 * Redraw part of the page without losing the keyboard position.
 *
 * Replacing `innerHTML` removes the focused control. Focus its replacement. If
 * there is none, focus the pane that held it, so Tab continues from there.
 * @param {() => void} render Replaces the markup.
 */
function keepFocus(render) {
  const control = document.activeElement ?? document.body;
  const selector = controlSelector(control);
  const pane = control.parentElement?.closest('[id]');
  render();
  if (control.isConnected) return;
  const replacement = selector && document.querySelector(selector);
  if (replacement) {
    focusQuietly(replacement);
  } else if (pane?.isConnected) {
    pane.tabIndex = -1;
    focusQuietly(pane);
  }
}
