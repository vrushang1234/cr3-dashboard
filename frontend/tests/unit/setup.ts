/**
 * jsdom has PointerEvent but no pointer capture, ResizeObserver or canvas. These stand-ins
 * behave like the browser for what the components use; the real behaviour is covered by the
 * Playwright tests in a real browser.
 */
import { afterEach } from 'vitest';
import { cleanup } from '@testing-library/react';
import { ALLOW_UNTRUSTED } from '../../src/hold/holdToRun.ts';

// Every event dispatched by a jsdom test is untrusted; production code refuses those.
ALLOW_UNTRUSTED.value = true;

const captures = new WeakMap<Element, Set<number>>();

Element.prototype.setPointerCapture = function setPointerCapture(this: Element, id: number) {
  let set = captures.get(this);
  if (set === undefined) {
    set = new Set();
    captures.set(this, set);
  }
  set.add(id);
};

Element.prototype.hasPointerCapture = function hasPointerCapture(this: Element, id: number) {
  return captures.get(this)?.has(id) ?? false;
};

Element.prototype.releasePointerCapture = function releasePointerCapture(
  this: Element,
  id: number,
) {
  if (captures.get(this)?.delete(id) === true) {
    this.dispatchEvent(new PointerEvent('lostpointercapture', { pointerId: id, bubbles: true }));
  }
};

class ResizeObserverStub {
  observe(): void {
    /* no layout in jsdom */
  }
  unobserve(): void {
    /* no layout in jsdom */
  }
  disconnect(): void {
    /* no layout in jsdom */
  }
}
if (!('ResizeObserver' in globalThis)) {
  globalThis.ResizeObserver = ResizeObserverStub;
}

// No canvas in jsdom: report "no 2D/WebGL context", as a browser without support would.
HTMLCanvasElement.prototype.getContext = function getContext() {
  return null;
} as typeof HTMLCanvasElement.prototype.getContext;

if ((window as Partial<Window>).matchMedia === undefined) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList;
}

afterEach(() => {
  cleanup();
});
