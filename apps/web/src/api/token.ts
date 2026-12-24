/** The access token for a shared server, kept in this browser. A server that only answers to
 * this machine, or that sits behind a sign-in proxy, needs none. */
const KEY = "rs3wb.token";

let target: string | null = null;
const listeners = new Set<() => void>();

/**
 * Which workbench this page talks to. A browser has only the server that the page came from, so
 * this stays null. The desktop app switches between several, each with its own access token.
 */
export const activeTarget = {
  get: () => target,
  set(next: string) {
    if (next === target) return;
    target = next;
    for (const listener of listeners) listener();
  },
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};

const key = () => (target === null ? KEY : `${KEY}:${target}`);

/** Always that of the active target. No other can be read, so none can be sent to it. */
export const accessToken = {
  get: () => localStorage.getItem(key()),
  set: (token: string) => localStorage.setItem(key(), token),
  clear: () => localStorage.removeItem(key()),
};
