/* workspace_forms.js: which form a key press belongs to.
 *
 * Every dialog is drawn in the same <dialog> element, one after another, so
 * "the form that was bound last" is not "the form of this dialog": a dialog
 * whose form was never bound would answer with the one before it. A form is
 * therefore kept with the element it was drawn in, dropped when that element
 * is drawn again, and found from the element that was pressed.
 *
 *   Forms.bind(root, form)   keep the form of a dialog or pop-out
 *   Forms.drop(root)         the element is about to hold something else
 *   Forms.of(el, anchorOf)   -> {root, form} | null; a pop-out without a form
 *                            of its own answers with its opener's (anchorOf)
 */
'use strict';

const Forms = (() => {
  const HOSTS = 'dialog, .popover5';
  const bound = new WeakMap();
  const bind = (root, form) => { bound.set(root, form); };
  const drop = (root) => { bound.delete(root); };
  function of(el, anchorOf) {
    let n = el && el.closest ? el.closest(HOSTS) : null;
    for (let hops = 0; n && hops < 8; hops++) {
      const form = bound.get(n);
      if (form) return {root: n, form};
      if (n.tagName === 'DIALOG') return null;
      const up = (anchorOf && anchorOf(n)) || n.parentElement;
      n = up && up.closest ? up.closest(HOSTS) : null;
    }
    return null;
  }
  return {bind, drop, of};
})();

if (typeof window !== 'undefined') window.Forms = Forms;
