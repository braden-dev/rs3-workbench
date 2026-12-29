import type { CSSProperties } from "react";
import { useNotify } from "../state/toasts";
import { useWorkspace } from "../state/workspace";
import { Icon } from "../ui/icons";
import { desktop, useDesktop, type UpdateProgress } from "./bridge";
import { percentOf, useInstallUpdate, useUpdate } from "./updating";

/** The desktop app's part of the top bar. */
export function DesktopControls() {
  const state = useDesktop();
  const notify = useNotify();
  const { setTab } = useWorkspace();
  if (!state) return null;
  return (
    <>
      <UpdatePill onOpenSettings={() => setTab("settings")} />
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

/** Only while there is a newer version. One click installs it, or leads to how that is done. */
function UpdatePill({ onOpenSettings }: { onOpenSettings: () => void }) {
  const { version, canInstall } = useUpdate();
  const { install, progress } = useInstallUpdate();
  if (progress) return <ProgressPill progress={progress} />;
  if (!version) return null;
  if (!canInstall) {
    return (
      <button
        type="button"
        className="badge badge-button badge-update badge-update-by-hand"
        aria-label={`Version v${version} is out`}
        title={`Version ${version} is out. The settings say how to get it`}
        onClick={onOpenSettings}
      >
        <Icon name="download" />
        <span className="version">v{version}</span>
      </button>
    );
  }
  return (
    <button
      type="button"
      className="badge badge-button badge-update"
      aria-label={`Update v${version}`}
      title={`Install version ${version} and restart. Your progress is kept`}
      onClick={install}
    >
      <Icon name="download" />
      <span>
        Update<span className="version"> v{version}</span>
      </span>
    </button>
  );
}

const STAGES: Record<UpdateProgress["stage"], string> = {
  checking: "Checking",
  downloading: "Downloading",
  installing: "Installing",
  restarting: "Restarting",
};

/** What the button turns into while it does its work. */
function ProgressPill({ progress }: { progress: UpdateProgress }) {
  const percent = percentOf(progress);
  const stage = STAGES[progress.stage];
  const text = percent === null ? `${stage}…` : `${stage} ${percent}%`;
  const style = percent === null ? {} : { "--progress": percent / 100 };
  return (
    <button
      type="button"
      className={`badge badge-button badge-update badge-updating fill ${
        percent === null ? "fill-unknown" : ""
      }`}
      style={style as CSSProperties}
      aria-label={text}
      title="The app restarts by itself when it is done"
      disabled
    >
      {percent === null ? (
        text
      ) : (
        <span>
          <span className="version">{stage} </span>
          {percent}%
        </span>
      )}
    </button>
  );
}
