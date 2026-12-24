import { useQueryClient } from "@tanstack/react-query";
import { accountKey, useAction } from "../../api/hooks";
import { api, data } from "../../api/client";
import { DesktopControls } from "../../desktop/DesktopControls";
import { useAccount, useAccounts } from "../../state/account";
import { formatAgo, MODE_LABELS, useNow } from "../../ui/format";
import { useGroups } from "../settings/groups";
import { PulseBar } from "./PulseBar";

export function TopBar() {
  const { accounts, select } = useAccounts();
  const account = useAccount();
  const group = useGroups().data?.find((g) => g.id === account.group_id);
  return (
    <header className="topbar">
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
        <span className={`badge mode-${account.account_mode}`}>
          {MODE_LABELS[account.account_mode]}
        </span>
        {!account.is_members && <span className="badge">Free to play</span>}
        {group && (
          <span
            className="badge badge-group"
            title={
              group.allows_item_transfer ? "Members can trade items" : "No item trading in this group"
            }
          >
            {group.name}
          </span>
        )}
        <DesktopControls />
        <SyncStats />
      </div>
      <PulseBar />
    </header>
  );
}

function SyncStats() {
  const account = useAccount();
  const client = useQueryClient();
  const now = useNow(60_000);
  const sync = useAction(
    () =>
      data(
        api.POST("/api/accounts/{account_id}/sync", {
          params: { path: { account_id: account.id } },
        }),
      ),
    {
      onSuccess: () => {
        void client.invalidateQueries({ queryKey: ["accounts"] });
        void client.invalidateQueries({ queryKey: accountKey(account.id) });
      },
    },
  );
  return (
    <div className="sync">
      <small>
        {account.synced_at ? `Stats from ${formatAgo(account.synced_at, now)}` : "Stats not synced"}
      </small>
      <button type="button" onClick={() => sync.mutate()} disabled={sync.isPending}>
        {sync.isPending ? "Syncing…" : "Sync stats"}
      </button>
    </div>
  );
}
