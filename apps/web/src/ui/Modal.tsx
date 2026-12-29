import { useLayoutEffect, useRef, type ClipboardEventHandler, type ReactNode } from "react";
import { Icon } from "./icons";

/**
 * Over everything else until it is closed: with its button, Escape, or a click beside it. The
 * browser keeps the focus inside, and it goes back to where it was after that.
 */
export function Modal({ title, className, onClose, onPaste, children }: {
  title: string;
  className?: string;
  onClose: () => void;
  onPaste?: ClipboardEventHandler<HTMLDialogElement>;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    const opener = document.activeElement;
    element?.showModal();
    return () => {
      element?.close();
      if (opener instanceof HTMLElement) opener.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      className={className ? `modal ${className}` : "modal"}
      aria-label={title}
      onPaste={onPaste}
      onCancel={(event) => {
        event.preventDefault(); // it closes by going away
        onClose();
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation(); // or the side panel would close as well
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <header className="modal-head">
        <h2>{title}</h2>
        <button type="button" className="icon-button quiet" aria-label="Close" onClick={onClose}>
          <Icon name="x" />
        </button>
      </header>
      {children}
    </dialog>
  );
}
