import { flushSync } from "react-dom";
import { useNotify } from "../state/toasts";
import { useWorkspace } from "../state/workspace";
import { desktop, useDesktop } from "./bridge";
import { CONNECTION_ID } from "./ConnectionSettings";

const SETTLING_MS = 1500;

/** The desktop app's part of the top bar. */
export function DesktopControls() {
  const state = useDesktop();
  const notify = useNotify();
  const goToConnection = useGoToConnection();
  if (!state) return null;
  return (
    <>
      <button
        type="button"
        className="badge badge-button"
        title="Change where the workbench runs"
        onClick={goToConnection}
      >
        {state.mode === "local" ? "Local" : `Server: ${state.target_label}`}
      </button>
      <button
        type="button"
        className="badge badge-button"
        aria-pressed={state.always_on_top}
        disabled={!state.can_stay_on_top}
        title={
          state.can_stay_on_top
            ? "Keep this window above others, such as the game"
            : "Wayland doesn't let apps do this. Your desktop's window menu can."
        }
        onClick={() => desktop.setAlwaysOnTop(!state.always_on_top).catch(notify)}
      >
        Pin on top
      </button>
    </>
  );
}

function useGoToConnection(): () => void {
  const { setTab } = useWorkspace();
  return () => {
    flushSync(() => setTab("routines"));
    const card = document.getElementById(CONNECTION_ID);
    if (!card?.parentElement) return;
    // The routines above it take up their space only once they have loaded, so follow it down.
    // The first call comes at once.
    const observer = new ResizeObserver(() => card.scrollIntoView());
    observer.observe(card.parentElement);
    setTimeout(() => observer.disconnect(), SETTLING_MS);
  };
}
