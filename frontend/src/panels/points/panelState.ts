import { useEffect, useState } from 'react';

/**
 * True once a confirmation's token has run out: `expiresInS` is the server's own lifetime from its
 * response (`Confirmation.expires_in_s`), counted from when the page got it. `token` keys the
 * timer: a new confirmation starts a new one; null cancels it. The dialog does not close by itself
 * (ruling 136(d)): the panel keeps it, disables its confirm button and says the token has expired.
 */
export function useConfirmationExpired(token: string | null, expiresInS: number | null): boolean {
  const [expiredToken, setExpiredToken] = useState<string | null>(null);
  useEffect(() => {
    if (token === null || expiresInS === null) return undefined;
    const timer = setTimeout(
      () => {
        setExpiredToken(token);
      },
      Math.max(0, expiresInS) * 1000,
    );
    return () => {
      clearTimeout(timer);
    };
  }, [token, expiresInS]);
  return token !== null && expiredToken === token;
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
