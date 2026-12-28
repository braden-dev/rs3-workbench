import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { components } from "../../api/schema";
import { accountKey } from "../../api/hooks";
import { api, data, type AccountMode, type GroupMode } from "../../api/client";
import { useAccount } from "../../state/account";
import { useIsCurrent, useWorkbenchMutation } from "../../state/identity";
import { useSession, useSignOut } from "../../state/session";
import { useNotify } from "../../state/toasts";
import { Field } from "../../ui/bits";
import { AccountForm, MODES } from "./AccountForm";
import { useGroups } from "./groups";

const GROUP_MODES: Record<GroupMode, string> = {
  group_ironman: "Group Ironman (members trade)",
  competitive_gim: "Competitive GIM (members trade)",
  clan_party: "Clan or friends (no trading)",
};

/** Ironman groups only take their own kind of account; anyone can join a clan party. */
const canJoin = (account: AccountMode, group: GroupMode) =>
  group === "clan_party" || (group as string) === account;

export function AccountSettings() {
  const account = useAccount();
  const client = useQueryClient();
  const notify = useNotify();
  const { is_admin, principal_id } = useSession();
  const signOut = useSignOut();
  const groups = useGroups().data ?? [];
  const [form, setForm] = useState<"character" | "group" | "delete" | null>(null);

  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["accounts"] });
    void client.invalidateQueries({ queryKey: accountKey(account.id) });
  };
  const path = { account_id: account.id };
  const update = useWorkbenchMutation({
    mutationFn: (changes: components["schemas"]["AccountChanges"]) =>
      data(api.PATCH("/api/accounts/{account_id}", { params: { path }, body: changes })),
    onError: (error) => notify(error),
    onSettled: refresh,
  });
  const remove = useWorkbenchMutation({
    mutationFn: () => data(api.DELETE("/api/accounts/{account_id}", { params: { path } })),
    onError: (error) => notify(error),
    onSettled: refresh,
  });

  const changeMode = (mode: AccountMode) => {
    const group = groups.find((g) => g.id === account.group_id);
    // Leave a group the new kind of account can't be in, instead of having the change refused.
    const mustLeave = group && !canJoin(mode, group.mode);
    update.mutate({ account_mode: mode, ...(mustLeave ? { group_id: null } : {}) });
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <h2>Character &amp; Group</h2>
        <span className="badge">{account.rsn}</span>
      </header>
      <div className="inline-form">
        <Field label="Account type">
          <select
            value={account.account_mode}
            disabled={update.isPending}
            onChange={(e) => changeMode(e.target.value as AccountMode)}
          >
            {MODES.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Group">
          <select
            value={account.group_id ?? ""}
            disabled={update.isPending}
            onChange={(e) => update.mutate({ group_id: e.target.value || null })}
          >
            <option value="">None</option>
            {groups
              .filter((group) => canJoin(account.account_mode, group.mode))
              // Anyone may leave a group, but an administrator lets characters into one.
              .filter((group) => is_admin || group.id === account.group_id)
              .map((group) => (
                <option key={group.id} value={group.id}>
                  {group.name}
                </option>
              ))}
          </select>
        </Field>
        <label className="check">
          <input
            type="checkbox"
            checked={account.is_members}
            disabled={update.isPending}
            onChange={(e) => update.mutate({ is_members: e.target.checked })}
          />
          Has membership
        </label>
      </div>
      {is_admin && (
        <div className="actions">
          <button type="button" onClick={() => setForm("character")}>
            Add a character
          </button>
          <button type="button" onClick={() => setForm("group")}>
            Create a group
          </button>
          <button type="button" className="quiet" onClick={() => setForm("delete")}>
            Remove {account.rsn}
          </button>
        </div>
      )}
      {signOut && (
        <p className="muted">
          Signed in as {principal_id}.{" "}
          <button type="button" className="link" onClick={signOut}>
            Sign out
          </button>
        </p>
      )}
      {form === "character" && <AccountForm onDone={() => setForm(null)} />}
      {form === "group" && (
        <GroupForm
          initialMode={(Object.keys(GROUP_MODES) as GroupMode[]).find((mode) =>
            canJoin(account.account_mode, mode),
          )}
          onDone={(group) => {
            setForm(null);
            if (canJoin(account.account_mode, group.mode)) update.mutate({ group_id: group.id });
            else notify(`Created ${group.name}. ${account.rsn} can’t join this kind of group.`);
          }}
        />
      )}
      {form === "delete" && (
        <div className="notice notice-error">
          <p>
            This deletes {account.rsn}&rsquo;s runs, wishlist and routine history from the workbench.
            It can&rsquo;t be undone.
          </p>
          <div className="actions">
            <button type="button" disabled={remove.isPending} onClick={() => remove.mutate()}>
              Delete everything for {account.rsn}
            </button>
            <button type="button" className="quiet" onClick={() => setForm(null)}>
              Keep it
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

function GroupForm({ initialMode = "clan_party", onDone }: {
  initialMode?: GroupMode;
  onDone: (group: components["schemas"]["Group"]) => void;
}) {
  const client = useQueryClient();
  const notify = useNotify();
  const isCurrent = useIsCurrent();
  const [name, setName] = useState("");
  const [mode, setMode] = useState(initialMode);
  const create = useWorkbenchMutation({
    mutationFn: () => data(api.POST("/api/groups", { body: { name, mode } })),
    onSuccess: async (group) => {
      await client.invalidateQueries({ queryKey: ["groups"] });
      if (!isCurrent()) return;
      onDone(group);
    },
    onError: (error) => notify(error),
  });
  return (
    <form
      className="inline-form"
      onSubmit={(event) => {
        event.preventDefault();
        create.mutate();
      }}
    >
      <Field label="Group name">
        <input required maxLength={60} value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label="Kind">
        <select value={mode} onChange={(e) => setMode(e.target.value as GroupMode)}>
          {Object.entries(GROUP_MODES).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </Field>
      <button type="submit" className="primary-action" disabled={create.isPending}>
        Create group
      </button>
    </form>
  );
}
