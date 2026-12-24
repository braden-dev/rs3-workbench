import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { AccountProvider } from "./state/account";
import { IdentityProvider } from "./state/identity";
import { SessionProvider } from "./state/session";
import { ToastProvider } from "./state/toasts";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root");

createRoot(root).render(
  <StrictMode>
    <IdentityProvider>
      <ToastProvider>
        <SessionProvider>
          <AccountProvider>
            <App />
          </AccountProvider>
        </SessionProvider>
      </ToastProvider>
    </IdentityProvider>
  </StrictMode>,
);
