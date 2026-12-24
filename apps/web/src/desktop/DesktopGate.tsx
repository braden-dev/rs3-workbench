import { useEffect, type ReactNode } from "react";
import { desktop, isDesktop, useDesktop } from "./bridge";
import { ConnectionSettings } from "./ConnectionSettings";

/** Holds the workbench back until there is one to talk to. In a browser there always is. */
export function DesktopGate({ children }: { children: ReactNode }) {
  const state = useDesktop();
  const localStatus = state?.mode === "local" ? state.local_status : null;
  const isStarting = localStatus === "starting";
  useEffect(() => {
    if (!isStarting) return;
    const timer = setInterval(() => void desktop.refresh(), 250);
    return () => clearInterval(timer);
  }, [isStarting]);

  if (!isDesktop || (state && !isStarting && localStatus !== "failed")) return children;
  return (
    <main className="welcome">
      <h1>RS3 Workbench</h1>
      {isStarting ? (
        <p className="empty">Starting your workbench…</p>
      ) : (
        <p className="notice notice-error">
          {state?.local_error ?? "The desktop app isn't answering. Restart it."}
        </p>
      )}
      {!isStarting && <ConnectionSettings />}
    </main>
  );
}
