import { useSyncStats } from "../../api/hooks";
import { DesktopControls } from "../../desktop/DesktopControls";
import { useAccount, useAccounts } from "../../state/account";
import { useIsDrawerOpen } from "../../state/workspace";
import { formatAgo, MODE_LABELS, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { useGroups } from "../settings/groups";
import { PulseBar } from "./PulseBar";

export function TopBar() {
  const { accounts, select } = useAccounts();
  const account = useAccount();
  const group = useGroups().data?.find((g) => g.id === account.group_id);
  return (
    <header className="topbar" inert={useIsDrawerOpen()}>
      <div className="topbar-row">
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
            {MODE_LABELS[account.account_mode]}
          </span>
          {!account.is_members && <span className="badge">Free to play</span>}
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
        <div className="topbar-end">
          <DesktopControls />
          <SyncStats />
        </div>
      </div>
      <PulseBar />
    </header>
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
