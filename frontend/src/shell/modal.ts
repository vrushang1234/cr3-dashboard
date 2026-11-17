import { createContext, useContext } from 'react';

/**
 * How dialogs talk to the shell. A ConfirmDialog registers itself while open; the shell then
 * makes everything inert except the Stop region and the dialog layer.
 */
export interface ModalHost {
  /** Element dialogs are portalled into (above the page, below the Stop region). */
  layer: HTMLElement | null;
  /** Registers an open dialog; returns the function that unregisters it. */
  register: () => () => void;
}

export const ModalHostContext = createContext<ModalHost | null>(null);

export function useModalHost(): ModalHost | null {
  return useContext(ModalHostContext);
}

/** A subtree pinned to a theme (the gallery shows both); dialogs opened from it follow it. */
export const ThemeScopeContext = createContext<'light' | 'dark' | null>(null);
