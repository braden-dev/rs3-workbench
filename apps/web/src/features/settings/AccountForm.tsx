import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, data, type AccountMode } from "../../api/client";
import { useAccounts } from "../../state/account";
import { useIsCurrent, useWorkbenchMutation } from "../../state/identity";
import { useNotify } from "../../state/toasts";
import { Field } from "../../ui/bits";
import { MODE_LABELS } from "../../ui/format";

export const MODES = Object.entries(MODE_LABELS) as [AccountMode, string][];

export function AccountForm({ onDone }: { onDone?: () => void }) {
  const client = useQueryClient();
  const notify = useNotify();
  const { select } = useAccounts();
  const isCurrent = useIsCurrent();
  const [rsn, setRsn] = useState("");
  const [mode, setMode] = useState<AccountMode>("main");
  const [isMembers, setIsMembers] = useState(true);
  const create = useWorkbenchMutation({
    mutationFn: () =>
      data(api.POST("/api/accounts", { body: { rsn, account_mode: mode, is_members: isMembers } })),
    onSuccess: async (account) => {
      await client.invalidateQueries({ queryKey: ["accounts"] });
      if (!isCurrent()) return;
      select(account.id);
      onDone?.();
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
      <Field label="RuneScape name">
        <input required maxLength={12} value={rsn} autoComplete="off" onChange={(e) => setRsn(e.target.value)} />
      </Field>
      <Field label="Account type">
        <select value={mode} onChange={(e) => setMode(e.target.value as AccountMode)}>
          {MODES.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </Field>
      <label className="check">
        <input type="checkbox" checked={isMembers} onChange={(e) => setIsMembers(e.target.checked)} />
        Has membership
      </label>
      <button type="submit" className="primary-action" disabled={create.isPending}>
        Add character
      </button>
    </form>
  );
}
