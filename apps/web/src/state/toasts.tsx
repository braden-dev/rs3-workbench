import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";

interface Toast {
  id: number;
  text: string;
  isError: boolean;
  undo?: () => void;
}

type Notify = (message: string | Error, undo?: () => void) => void;

const ToastContext = createContext<Notify>(() => undefined);
const VISIBLE_MS = 6000;
let nextId = 0;

/** Messages from the app itself that nobody has been shown yet. */
let waiting: readonly (string | Error)[] = [];
const listeners = new Set<() => void>();

/**
 * For what belongs to the app and not to whoever is using it: it is shown once, on whatever is on
 * screen by then. What `useNotify` is told goes away with the person or server that it was about.
 */
export function notifyAppWide(message: string | Error): void {
  waiting = [...waiting, message];
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const dismiss = useCallback((id: number) => {
    setToasts((all) => all.filter((toast) => toast.id !== id));
  }, []);
  const notify = useCallback<Notify>(
    (message, undo) => {
      const isError = message instanceof Error;
      const toast = {
        id: nextId++,
        text: isError ? message.message : message,
        isError,
        undo: isError ? undefined : undo,
      };
      setToasts((all) => [...all.slice(-2), toast]);
      setTimeout(() => dismiss(toast.id), VISIBLE_MS);
    },
    [dismiss],
  );
  const unseen = useSyncExternalStore(subscribe, () => waiting);
  // Only once this is on screen, so that one which is being replaced doesn't take any with it.
  useLayoutEffect(() => {
    if (waiting.length === 0) return;
    const messages = waiting;
    waiting = [];
    for (const message of messages) notify(message);
  }, [unseen, notify]);
  return (
    <ToastContext value={notify}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <button
            key={toast.id}
            type="button"
            className={toast.isError ? "toast toast-error" : "toast"}
            title={toast.undo ? "Undo" : "Dismiss"}
            onClick={() => {
              dismiss(toast.id);
              toast.undo?.();
            }}
          >
            {toast.text}
            {toast.undo && <strong>Undo</strong>}
          </button>
        ))}
      </div>
    </ToastContext>
  );
}

/** Show a short message. Errors are styled as such. */
export const useNotify = () => useContext(ToastContext);
