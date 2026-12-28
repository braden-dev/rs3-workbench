import { useRefreshAfterWikiSync } from "./api/hooks";
import { ConnectionSettings } from "./desktop/ConnectionSettings";
import { AccountForm } from "./features/settings/AccountForm";
import { Aside } from "./features/aside/Aside";
import { ItemsTab } from "./features/items/ItemsTab";
import { Routines } from "./features/routines/Routines";
import { RunTab } from "./features/run/RunTab";
import { SettingsTab } from "./features/settings/SettingsTab";
import { Tabs } from "./features/topbar/Tabs";
import { TopBar } from "./features/topbar/TopBar";
import { WikiReaderProvider } from "./features/wiki/WikiReader";
import { WikiSplit } from "./features/wiki/WikiSplit";
import { useAccounts } from "./state/account";
import { useSession } from "./state/session";
import { useIsDrawerOpen, useWorkspace, WorkspaceProvider } from "./state/workspace";
import { Pending } from "./ui/bits";

export function App() {
  const { account, accounts, isLoading, error } = useAccounts();
  useRefreshAfterWikiSync();
  if (isLoading || error) {
    return (
      <main className="welcome">
        <Pending error={error} onRetry={() => location.reload()} />
        <ConnectionSettings />
      </main>
    );
  }
  if (!account || accounts.length === 0) return <Welcome />;
  return (
    // A new character gets a fresh workspace: no run, search or inspector carries over.
    <WorkspaceProvider key={account.id}>
      <WikiReaderProvider>
        <TopBar />
        <Workspace />
      </WikiReaderProvider>
    </WorkspaceProvider>
  );
}

function Welcome() {
  const { principal_id, is_admin } = useSession();
  if (!is_admin) {
    return (
      <main className="welcome">
        <h1>RS3 Workbench</h1>
        <p>
          You&rsquo;re signed in as {principal_id}, but none of your characters are here yet. Ask
          whoever runs this server to add them.
        </p>
        <ConnectionSettings />
      </main>
    );
  }
  return (
    <main className="welcome">
      <h1>RS3 Workbench</h1>
      <p>Add a character to start. Everything here adapts to what that account can do.</p>
      <AccountForm />
      <ConnectionSettings />
    </main>
  );
}

function Workspace() {
  const { tab, isNarrow } = useWorkspace();
  return (
    <WikiSplit aside={<Aside />}>
      <div className="primary" inert={useIsDrawerOpen()}>
        {isNarrow && <Tabs />}
        <main>
          {tab === "run" && <RunTab />}
          {tab === "items" && <ItemsTab />}
          {tab === "routines" && <Routines />}
          {tab === "settings" && <SettingsTab />}
        </main>
      </div>
    </WikiSplit>
  );
}
