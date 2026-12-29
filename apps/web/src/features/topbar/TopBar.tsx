import { useSyncStats } from "../../api/hooks";
import { DesktopControls } from "../../desktop/DesktopControls";
import { useAccount, useAccounts } from "../../state/account";
import { useIsDrawerOpen, useWorkspace } from "../../state/workspace";
import { formatAgo, MODE_ABBREVIATIONS, MODE_LABELS, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { useAssistant } from "../chat/enabled";
import { useGroups } from "../settings/groups";
import { PulseBar } from "./PulseBar";
import { Tabs } from "./Tabs";

export function TopBar() {
  const { accounts, select } = useAccounts();
  const account = useAccount();
  const group = useGroups().data?.find((g) => g.id === account.group_id);
  const isBehindDrawer = useIsDrawerOpen();
  const { isNarrow } = useWorkspace();
  return (
    <>
      <header className="topbar" inert={isBehindDrawer}>
        <div className="topbar-start">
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
          <AssistantToggle />
          <SyncStats />
        </div>
      </header>
      {/* Outside of it, because only the header stays in view on wide screens. */}
      <PulseBar isInert={isBehindDrawer} />
    </>
  );
}

/** The quick way to what is in Settings as well. */
function AssistantToggle() {
  const [isOn, setOn] = useAssistant();
  return (
    <button
      type="button"
      className="icon-button assistant-toggle"
      aria-label="AI Assistant"
      aria-pressed={isOn}
      title={isOn ? "Hide the AI assistant" : "Show the AI assistant"}
      onClick={() => setOn(!isOn)}
    >
      <Icon name="sparkles" />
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
