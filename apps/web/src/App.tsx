import { lazy, Suspense } from "react";
import { AboutChangelog } from "./features/changelog/Changelog";
import { FeedbackButton } from "./features/feedback/Feedback";
import { FeedbackInbox } from "./features/feedback/Inbox";
import { useRefreshAfterWikiSync } from "./api/hooks";
import { ConnectionSettings } from "./desktop/ConnectionSettings";
import { AccountForm } from "./features/settings/AccountForm";
import { Aside } from "./features/aside/Aside";
import "./features/notes/notes.css";
import { ItemsTab } from "./features/items/ItemsTab";
import { Routines } from "./features/routines/Routines";
import { RunTab } from "./features/run/RunTab";
import { TrackingProvider } from "./features/run/Tracking";
import { SkillingTab } from "./features/skilling/SkillingTab";
import { SettingsTab } from "./features/settings/SettingsTab";
import { Tabs } from "./features/topbar/Tabs";
import { TopBar } from "./features/topbar/TopBar";
import { WikiReaderProvider } from "./features/wiki/WikiReader";
import { WikiSplit } from "./features/wiki/WikiSplit";
import { useAccounts } from "./state/account";
import { useSession } from "./state/session";
import { useIsDrawerOpen, useWorkspace, WorkspaceProvider } from "./state/workspace";
import { Pending } from "./ui/bits";

const Notes = lazy(() => import("./features/notes/Notes"));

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
    <WorkspaceProvider accountId={account.id}>
      <WikiReaderProvider>
        <TopBar />
        <TrackingProvider><Workspace /></TrackingProvider>
      </WikiReaderProvider>
    </WorkspaceProvider>
  );
}

function Welcome() {
  const { principal_id, is_admin } = useSession();
  return (
    <main className="welcome">
      <header className="panel-head">
        <h1>RS3 Workbench</h1>
        <FeedbackButton tab="welcome" />
      </header>
      {is_admin ? (
        <>
          <p>Add a character to start. Everything here adapts to what that account can do.</p>
          <AccountForm />
        </>
      ) : (
        <>
          <p>
            You&rsquo;re signed in as {principal_id}, but none of your characters are here yet. Ask
            whoever runs this server to add them.
          </p>
        </>
      )}
      <ConnectionSettings />
      <AboutChangelog />
      <FeedbackInbox />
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
          {tab === "skilling" && <SkillingTab />}
          {tab === "items" && <ItemsTab />}
          {tab === "routines" && <Routines />}
          {tab === "notes" && (
            <Suspense fallback={<Pending error={null} />}><Notes /></Suspense>
          )}
          {tab === "settings" && <SettingsTab />}
        </main>
      </div>
    </WikiSplit>
  );
}
