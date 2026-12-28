import { useNotify } from "../state/toasts";
import { useWorkspace } from "../state/workspace";
import { Icon } from "../ui/icons";
import { desktop, useDesktop } from "./bridge";
import { useInstallUpdate, useUpdate } from "./updating";

/** The desktop app's part of the top bar. */
export function DesktopControls() {
  const state = useDesktop();
  const notify = useNotify();
  const { setTab } = useWorkspace();
  if (!state) return null;
  return (
    <>
      <UpdatePill />
      <button
        type="button"
        className="badge badge-button connection"
        title={`Runs ${state.mode === "local" ? "locally" : `on ${state.target_label}`}. Change that`}
        // Desktop & Connection is the first thing there.
        onClick={() => setTab("settings")}
      >
        {state.mode === "local" ? (
          "Local"
        ) : (
          <>
            Server<span className="host">: {state.target_label}</span>
          </>
        )}
      </button>
      <button
        type="button"
        className="icon-button"
        aria-label="Pin on top"
        aria-pressed={state.always_on_top}
        disabled={!state.can_stay_on_top}
        title={
          state.can_stay_on_top
            ? "Keep this window above others, such as the game"
            : "Wayland doesn't let apps do this. Your desktop's window menu can."
        }
        onClick={() => desktop.setAlwaysOnTop(!state.always_on_top).catch(notify)}
      >
        <Icon name="pin" />
      </button>
    </>
  );
}

/** Only for an update that one click can install. Everything else about them is in the settings. */
function UpdatePill() {
  const { version } = useUpdate();
  const { install, isInstalling } = useInstallUpdate();
  if (!version) return null;
  return (
    <button
      type="button"
      className="badge badge-button badge-update"
      aria-label={isInstalling ? undefined : `Update v${version}`}
      title={`Install version ${version} and restart. Your progress is kept`}
      disabled={isInstalling}
      onClick={install}
    >
      {isInstalling ? (
        "Updating…"
      ) : (
        <>
          Update<span className="version"> v{version}</span>
        </>
      )}
    </button>
  );
}
