import { useSyncExternalStore } from 'react';

/** "system" follows the operating system; the others pin a theme. */
export type ThemePreference = 'system' | 'light' | 'dark';
export type ResolvedTheme = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'cr3-dashboard.theme';

function readStored(): ThemePreference {
  try {
    const v = window.localStorage.getItem(THEME_STORAGE_KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

function systemTheme(): ResolvedTheme {
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

let preference: ThemePreference = 'system';
const listeners = new Set<() => void>();
let started = false;

function apply(): void {
  const root = document.documentElement;
  if (preference === 'system') delete root.dataset.theme;
  else root.dataset.theme = preference;
  for (const l of listeners) l();
}

/** Applies the stored preference to <html> and starts following OS changes. Call once at boot. */
export function initTheme(): void {
  if (started) return;
  started = true;
  preference = readStored();
  apply();
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (preference === 'system') apply();
  });
}

export function setThemePreference(next: ThemePreference): void {
  preference = next;
  try {
    if (next === 'system') window.localStorage.removeItem(THEME_STORAGE_KEY);
    else window.localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // storage unavailable: the choice lasts for this page only
  }
  apply();
}

export function getThemePreference(): ThemePreference {
  return preference;
}

export function resolvedTheme(): ResolvedTheme {
  return preference === 'system' ? systemTheme() : preference;
}

/** Subscribes to any change of the effective theme (preference or OS). */
export function subscribeTheme(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useThemePreference(): ThemePreference {
  return useSyncExternalStore(subscribeTheme, getThemePreference, () => 'system');
}

/**
 * Calls `onChange` whenever the colours an element inherits may have changed: the global
 * preference, the OS scheme, or a data-theme attribute anywhere on the page. Canvas-based
 * components use it to re-read their CSS custom properties.
 */
export function watchThemeChanges(onChange: () => void): () => void {
  const off = subscribeTheme(onChange);
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  mq.addEventListener('change', onChange);
  const mo = new MutationObserver(onChange);
  mo.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme'],
    subtree: true,
  });
  return () => {
    off();
    mq.removeEventListener('change', onChange);
    mo.disconnect();
  };
}

/** Reads a colour custom property as seen by `element`. */
export function cssVar(element: Element, name: string, fallback = '#888888'): string {
  const v = getComputedStyle(element).getPropertyValue(name).trim();
  return v === '' ? fallback : v;
}
