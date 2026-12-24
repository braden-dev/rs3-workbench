import { ConnectionSettings } from "./desktop/ConnectionSettings";
import { AccountForm } from "./features/settings/AccountForm";
import { Aside } from "./features/aside/Aside";
import { ItemsTab } from "./features/items/ItemsTab";
import { RoutinesTab } from "./features/routines/RoutinesTab";
import { RunTab } from "./features/run/RunTab";
import { TopBar } from "./features/topbar/TopBar";
import { useAccounts } from "./state/account";
import { useSession } from "./state/session";
import { useWorkspace, WorkspaceProvider, type Tab } from "./state/workspace";
import { Pending } from "./ui/bits";

const TABS: { id: Tab; label: string }[] = [
  { id: "run", label: "Run" },
  { id: "items", label: "Items" },
  { id: "routines", label: "Routines & settings" },
];

export function App() {
  const { account, accounts, isLoading, error } = useAccounts();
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
      <div className="primary">
        <nav className="tabs" aria-label="Workspace">
          {TABS.map(({ id, label }) => (
            <button
              key={id}
              type="button"
              aria-current={tab === id ? "page" : undefined}
              onClick={() => setTab(id)}
            >
              {label}
            </button>
          ))}
          <button
            type="button"
            className="aside-toggle"
            aria-expanded={isAsideOpen}
            onClick={() => setAsideOpen(!isAsideOpen)}
          >
            Get &amp; Go / Ask
          </button>
        </nav>
        <main>
          {tab === "run" && <RunTab />}
          {tab === "items" && <ItemsTab />}
          {tab === "routines" && <RoutinesTab />}
        </main>
      </div>
      <Aside />
    </div>
  );
}
