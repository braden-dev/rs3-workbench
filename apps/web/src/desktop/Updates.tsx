import type { CSSProperties } from "react";
import { useNotify } from "../state/toasts";
import { StatusChip } from "../ui/bits";
import { desktop, useDesktop, type UpdateProgress } from "./bridge";
import { OWN_BUILD, percentOf, useInstallUpdate, useUpdate } from "./updating";

/** Which version this is, and what can be done if there is a newer one. */
export function Updates() {
  const isRemote = useDesktop()?.mode === "remote";
  const notify = useNotify();
  const { isServerUpdated, serverVersion, info, version, canInstall, error, isChecking, checkNow } =
    useUpdate();
  const { install, progress, isInstalling } = useInstallUpdate();
  const current = info?.current_version ?? OWN_BUILD.version;
  return (
    <div className="updates" role="group" aria-label="App version">
      <p>
        Desktop app {current}{" "}
        {isServerUpdated && <StatusChip status="unknown" label="Server updated" />}
      </p>
      {isServerUpdated && (
        <p className="muted">
          {serverVersion === OWN_BUILD.version
            ? "The server has another build of this version. "
            : `The server is at ${serverVersion}. `}
          Its web app always matches it.
        </p>
      )}
      {error && <p className="notice notice-error">{error.message}</p>}
      {info && !isChecking && (
        <p className="muted" role="status">
          {info.available
            ? `Version ${info.latest_version} is out.`
            : !info.reason && "This is the newest version."}{" "}
          {info.reason && `${info.reason}.`}
        </p>
      )}
      {progress && <InstallProgress progress={progress} />}
      <div className="actions">
        {version && canInstall && (
          <button
            type="button"
            className="primary-action"
            disabled={isInstalling}
            onClick={install}
          >
            {isInstalling ? "Updating…" : `Install ${version} & restart`}
          </button>
        )}
        <button type="button" disabled={isChecking || isInstalling} onClick={checkNow}>
          {isChecking ? "Checking…" : "Check for update"}
        </button>
        {isRemote && (
          <button type="button" onClick={() => desktop.openWebApp().catch(notify)}>
            Open web app
          </button>
        )}
      </div>
    </div>
  );
}

const megabytes = (bytes: number) => (bytes / 1_000_000).toFixed(1);

function describe(progress: UpdateProgress): string {
  switch (progress.stage) {
    case "checking":
      return "Checking for the newest version…";
    case "downloading": {
      const { downloaded, total } = progress;
      const percent = percentOf(progress);
      if (percent === null || total === null) {
        return `Downloading update — ${megabytes(downloaded)} MB downloaded`;
      }
      const sizes = `${megabytes(Math.min(downloaded, total))} / ${megabytes(total)} MB`;
      return `Downloading update — ${sizes} (${percent}%)`;
    }
    case "installing":
      return "Verifying & installing…";
    case "restarting":
      return "Restarting…";
  }
}

function InstallProgress({ progress }: { progress: UpdateProgress }) {
  const percent = percentOf(progress);
  const text = describe(progress);
  const style = percent === null ? {} : { "--progress": percent / 100 };
  return (
    <div className="update-progress">
      <div
        role="progressbar"
        aria-label="Update"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent ?? undefined}
        aria-valuetext={text}
        className={percent === null ? "fill fill-unknown" : "fill"}
        style={style as CSSProperties}
      />
      <p>{text}</p>
    </div>
  );
}
