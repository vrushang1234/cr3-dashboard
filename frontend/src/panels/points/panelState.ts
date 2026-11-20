import { useEffect, useState } from 'react';

/**
 * Calls `onExpired` when a confirmation's token has run out: `expiresInS` is the server's own
 * lifetime from its response (`Confirmation.expires_in_s`), counted from when the page got it.
 * `token` keys the timer: a new confirmation starts a new one; null cancels it.
 */
export function useConfirmationExpiry(
  token: string | null,
  expiresInS: number | null,
  onExpired: () => void,
): void {
  useEffect(() => {
    if (token === null || expiresInS === null) return undefined;
    const timer = setTimeout(onExpired, Math.max(0, expiresInS) * 1000);
    return () => {
      clearTimeout(timer);
    };
    // `onExpired` only clears this panel's own state; the timer is keyed on the token.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, expiresInS]);
}

/**
 * Runs `clear` when `key` changes (during render, as the panels drop a stale dialog): an error
 * message is removed when what it was about has changed. The first value never clears anything.
 */
export function useClearWhenChanged(key: string, clear: () => void): void {
  const [seen, setSeen] = useState(key);
  if (seen !== key) {
    setSeen(key);
    clear();
  }
}
