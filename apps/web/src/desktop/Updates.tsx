import { useNotify } from "../state/toasts";
import { StatusChip } from "../ui/bits";
import { desktop, useDesktop } from "./bridge";
import { OWN_BUILD, useInstallUpdate, useUpdate } from "./updating";

/** Which version this is, and what can be done if there is a newer one. */
export function Updates() {
  const isRemote = useDesktop()?.mode === "remote";
  const notify = useNotify();
  const { isServerUpdated, serverVersion, info, version, canInstall, error, isChecking, checkNow } =
    useUpdate();
  const { install, isInstalling } = useInstallUpdate();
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
      <div className="actions">
        {version && canInstall && (
          <button
            type="button"
            className="primary-action"
            disabled={isInstalling}
            onClick={install}
          >
            {isInstalling ? "Installing…" : `Install ${version} & restart`}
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
