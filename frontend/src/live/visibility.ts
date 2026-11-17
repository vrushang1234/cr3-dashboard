import { useEffect, useState, type RefObject } from 'react';
import type { LiveStore } from './store.ts';

type Part = 'plots' | 'viewer';

const reported = new WeakMap<LiveStore, Record<Part, boolean>>();

/**
 * The plots panel and the 3D panel each know only their own visibility, while the store reports
 * both to the server in one message. This keeps the latest value of each and forwards the pair.
 */
export function reportVisibility(store: LiveStore, part: Part, visible: boolean): void {
  const current = reported.get(store) ?? { plots: false, viewer: false };
  const next = { ...current, [part]: visible };
  reported.set(store, next);
  store.setSelfTestVisibility({ plotsVisible: next.plots, viewerVisible: next.viewer });
}

export function documentIsVisible(): boolean {
  return document.visibilityState === 'visible';
}

/** True while the document is visible. */
export function useDocumentVisible(): boolean {
  const [visible, setVisible] = useState(documentIsVisible);
  useEffect(() => {
    const onChange = (): void => {
      setVisible(documentIsVisible());
    };
    document.addEventListener('visibilitychange', onChange);
    return (): void => {
      document.removeEventListener('visibilitychange', onChange);
    };
  }, []);
  return visible;
}

/**
 * True while the element is on screen (at least partly in the viewport) and the document is
 * visible. Without IntersectionObserver (jsdom) the element counts as on screen.
 */
export function useOnScreen(ref: RefObject<Element | null>): boolean {
  const documentVisible = useDocumentVisible();
  const [intersecting, setIntersecting] = useState(true);
  useEffect(() => {
    const element = ref.current;
    if (element === null || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((entries) => {
      const last = entries[entries.length - 1];
      if (last !== undefined) setIntersecting(last.isIntersecting);
    });
    observer.observe(element);
    return (): void => {
      observer.disconnect();
    };
  }, [ref]);
  return documentVisible && intersecting;
}
