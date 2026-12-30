import { FeedbackButton } from "../feedback/Feedback";
import { useSyncStats } from "../../api/hooks";
import { DesktopControls } from "../../desktop/DesktopControls";
import { useAccount, useAccounts } from "../../state/account";
import { useIsDrawerOpen, useWorkspace } from "../../state/workspace";
import { formatAgo, MODE_ABBREVIATIONS, MODE_LABELS, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { useAssistant } from "../chat/enabled";
import { useGroups } from "../settings/groups";
import { useWiki } from "../wiki/WikiReader";
import { PulseBar } from "./PulseBar";
import { Tabs } from "./Tabs";

export function TopBar() {
  const { accounts, select } = useAccounts();
  const account = useAccount();
  const group = useGroups().data?.find((g) => g.id === account.group_id);
  const isBehindDrawer = useIsDrawerOpen();
  const { show, minimize, tabs } = useWiki();
  const { isNarrow, tab, hasBack, hasForward, isWikiShown } = useWorkspace();
  const resume = !isWikiShown && tabs.length > 0;
  const wikiLabel = isWikiShown ? "Hide the wiki"
    : resume ? `Resume Wiki (${tabs.length} open ${tabs.length === 1 ? "tab" : "tabs"})` : "Open Wiki";
  return (
    <>
      <header className="topbar" inert={isBehindDrawer}>
        <div className="topbar-start">
          <div className="workspace-arrows">
            <button type="button" className="icon-button quiet" aria-label="Workspace back"
              title="Back (Alt + ←)" disabled={!hasBack} onClick={() => history.back()}>
              <Icon name="arrow-left" size={16} />
            </button>
            <button type="button" className="icon-button quiet" aria-label="Workspace forward"
              title="Forward (Alt + →)" disabled={!hasForward} onClick={() => history.forward()}>
              <Icon name="arrow-right" size={16} />
            </button>
          </div>
          <select
            className="account-select"
            aria-label="Character"
            value={account.id}
            onChange={(event) => select(event.target.value)}
          >
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.rsn}
              </option>
            ))}
          </select>
          <div className="badges">
            <span className={`badge mode-${account.account_mode}`} title={MODE_LABELS[account.account_mode]}>
              <span className="long">{MODE_LABELS[account.account_mode]}</span>
              <span className="short">{MODE_ABBREVIATIONS[account.account_mode]}</span>
            </span>
            {!account.is_members && (
              <span className="badge" title="Free to play">
                <span className="long">Free to play</span>
                <span className="short">F2P</span>
              </span>
            )}
            {group && (
              <span
                className="badge badge-group"
                title={`${group.name}: ${
                  group.allows_item_transfer ? "members can trade items" : "no item trading"
                }`}
              >
                {group.name}
              </span>
            )}
          </div>
        </div>
        {!isNarrow && <Tabs />}
        <div className="topbar-end">
          <DesktopControls />
          <button type="button" className="icon-button quiet wiki-toggle" aria-label={wikiLabel}
            title={isWikiShown || resume ? wikiLabel : "Search the RuneScape Wiki"}
            onClick={isWikiShown ? minimize : show}>
            <Icon name="book" size={18} />
            {resume && <small>{tabs.length}</small>}
          </button>
          <FeedbackButton tab={tab} />
          <SyncStats />
          <AsideRestore />
        </div>
      </header>
      {/* Outside of it, because only the header stays in view on wide screens. */}
      <PulseBar isInert={isBehindDrawer} />
    </>
  );
}

/** Where the side panel was, once it is put away. The wiki in its place has a button for it too. */
function AsideRestore() {
  const { isAsideCollapsed, setAsideOpen } = useWorkspace();
  const { isDocked } = useWiki();
  const [isAssistantOn] = useAssistant();
  if (!isAsideCollapsed || isDocked) return null;
  return (
    <button
      type="button"
      className="icon-button aside-restore"
      aria-label="Show the side panel"
      title={isAssistantOn ? "Show Lookup & AI" : "Show Lookup"}
      onClick={() => setAsideOpen(true)}
    >
      <Icon name="panel-right" />
    </button>
  );
}

function SyncStats() {
  const { synced_at } = useAccount();
  const now = useNow(60_000);
  const sync = useSyncStats();
  const age = synced_at && formatAgo(synced_at, now);
  return (
    <button
      type="button"
      className={sync.isPending ? "icon-button sync is-busy" : "icon-button sync"}
      aria-label={sync.isPending ? "Syncing stats" : "Sync stats"}
      title={age ? `Stats from ${age}. Read them again` : "Stats not synced yet. Read them now"}
      disabled={sync.isPending}
      onClick={() => sync.mutate(undefined)}
    >
      <Icon name="refresh" />
      <small>{age ? age.replace(/^just | ago$/, "") : "Sync"}</small>
    </button>
  );
}
