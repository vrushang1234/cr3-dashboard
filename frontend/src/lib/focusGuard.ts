/**
 * The focus rule (ruling 138(a)): the press that gives the browser window its focus never commands
 * the robot. One capture-phase guard on the window swallows a pointer press that arrives while the
 * document does not have focus, and the mouse events and the click that follow it, when its target
 * is a button, switch, slider, checkbox, radio or select that is not inside an element marked
 * `data-press-free`. Silent: nothing is shown. The next press, with focus, works.
 *
 * Exempt (marked): Stop, Disable, every Cancel and "back" button, and the controls that only change
 * what the page shows. Text fields are not guarded: typing in one sends nothing and needs focus.
 * Keyboard activation is untouched: a key press only reaches a document that has focus.
 */
export const PRESS_FREE_ATTRIBUTE = 'data-press-free';

const GUARDED =
  'button, [role="switch"], select, input[type="range"], input[type="checkbox"], input[type="radio"]';

function isGuardedTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return target.closest(GUARDED) !== null && target.closest(`[${PRESS_FREE_ATTRIBUTE}]`) === null;
}

export function installFocusGuard(doc: Document = document): () => void {
  const win = doc.defaultView;
  if (win === null) return () => undefined;
  // True from a swallowed press until the next press or key: its follow-up events are swallowed.
  let swallowing = false;
  const swallow = (event: Event): void => {
    event.stopImmediatePropagation();
    event.preventDefault();
  };
  const down = (event: Event): void => {
    swallowing = !doc.hasFocus() && isGuardedTarget(event.target);
    if (swallowing) swallow(event);
  };
  const follow = (event: Event): void => {
    if (swallowing) swallow(event);
  };
  const click = (event: Event): void => {
    if (!swallowing) return;
    swallowing = false;
    swallow(event);
  };
  const key = (): void => {
    swallowing = false;
  };
  const listeners: [string, (e: Event) => void][] = [
    ['pointerdown', down],
    ['mousedown', follow],
    ['touchstart', follow],
    ['pointerup', follow],
    ['mouseup', follow],
    ['click', click],
    ['keydown', key],
  ];
  for (const [name, fn] of listeners) win.addEventListener(name, fn, true);
  return () => {
    for (const [name, fn] of listeners) win.removeEventListener(name, fn, true);
  };
}
