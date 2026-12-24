import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

interface Toast {
  id: number;
  text: string;
  isError: boolean;
}

type Notify = (message: string | Error) => void;

const ToastContext = createContext<Notify>(() => undefined);
const VISIBLE_MS = 6000;
let nextId = 0;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const dismiss = useCallback((id: number) => {
    setToasts((all) => all.filter((toast) => toast.id !== id));
  }, []);
  const notify = useCallback<Notify>(
    (message) => {
      const isError = message instanceof Error;
      const toast = { id: nextId++, text: isError ? message.message : message, isError };
      setToasts((all) => [...all.slice(-2), toast]);
      setTimeout(() => dismiss(toast.id), VISIBLE_MS);
    },
    [dismiss],
  );
  return (
    <ToastContext value={notify}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <button
            key={toast.id}
            type="button"
            className={toast.isError ? "toast toast-error" : "toast"}
            title="Dismiss"
            onClick={() => dismiss(toast.id)}
          >
            {toast.text}
          </button>
        ))}
      </div>
    </ToastContext>
  );
}

/** Show a short message. Errors are styled as such. */
export const useNotify = () => useContext(ToastContext);
