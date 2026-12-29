import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { desktop, isDesktop } from "./desktop/bridge";
import { DesktopGate } from "./desktop/DesktopGate";
import { prepareChangelog } from "./features/changelog/changelog";
import { WhatsNew } from "./features/changelog/Changelog";
import { AccountProvider } from "./state/account";
import { IdentityProvider } from "./state/identity";
import { SessionProvider } from "./state/session";
import { ToastProvider } from "./state/toasts";
import "./styles.css";

prepareChangelog();
const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root");

function start(container: HTMLElement) {
  createRoot(container).render(
    <StrictMode>
      <IdentityProvider>
        <ToastProvider>
          <DesktopGate>
            <SessionProvider>
              <AccountProvider>
                <App />
                <WhatsNew />
              </AccountProvider>
            </SessionProvider>
          </DesktopGate>
        </ToastProvider>
      </IdentityProvider>
    </StrictMode>,
  );
}

if (isDesktop) {
  // Which workbench this is comes first: finding out later would look like switching to it. If
  // the app doesn't say, `DesktopGate` does.
  void desktop
    .refresh()
    .catch(console.error)
    .then(() => start(root));
} else {
  start(root);
}
