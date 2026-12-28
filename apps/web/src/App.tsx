import { useRefreshAfterWikiSync } from "./api/hooks";
import { ConnectionSettings } from "./desktop/ConnectionSettings";
import { AccountForm } from "./features/settings/AccountForm";
import { Aside } from "./features/aside/Aside";
import { ItemsTab } from "./features/items/ItemsTab";
import { Routines } from "./features/routines/Routines";
import { RunTab } from "./features/run/RunTab";
import { SettingsTab } from "./features/settings/SettingsTab";
import { TopBar } from "./features/topbar/TopBar";
import { useAccounts } from "./state/account";
import { useSession } from "./state/session";
import { useIsDrawerOpen, useWorkspace, WorkspaceProvider, type Tab } from "./state/workspace";
import { Pending } from "./ui/bits";
import { Icon, type IconName } from "./ui/icons";

const TABS: { id: Tab; label: string; icon: IconName }[] = [
  { id: "run", label: "Quests & Run", icon: "scroll" },
  { id: "items", label: "Items", icon: "pouch" },
  { id: "routines", label: "Routines", icon: "calendar" },
  { id: "settings", label: "Settings", icon: "gear" },
];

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
      <TopBar />
      <Workspace />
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
  const { tab, setTab, isAsideOpen, setAsideOpen } = useWorkspace();
  return (
    <div className="workspace">
      <div className="primary" inert={useIsDrawerOpen()}>
        <nav className="tabs" aria-label="Workspace">
          {TABS.map(({ id, label, icon }) => (
            <button
              key={id}
              type="button"
              aria-current={tab === id ? "page" : undefined}
              onClick={() => setTab(id)}
            >
              <Icon name={icon} size={18} />
              {label}
            </button>
          ))}
          <button
            type="button"
            className="aside-toggle"
            aria-expanded={isAsideOpen}
            onClick={() => setAsideOpen(!isAsideOpen)}
          >
            <Icon name="map-pin" size={18} />
            Get &amp; Go / Ask
          </button>
        </nav>
        <main>
          {tab === "run" && <RunTab />}
          {tab === "items" && <ItemsTab />}
          {tab === "routines" && <Routines />}
          {tab === "settings" && <SettingsTab />}
        </main>
      </div>
      <Aside />
    </div>
  );
}
