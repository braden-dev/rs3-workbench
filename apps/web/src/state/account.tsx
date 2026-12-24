import { useQuery } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { api, data, type Account } from "../api/client";
import { useIsCurrent } from "./identity";

const KEY = "rs3wb.account";

/**
 * Which character this tab shows. The tab's own choice wins; localStorage only supplies the
 * starting point for new tabs, so switching here never changes a tab that is already open.
 */
function remembered(): string | null {
  return sessionStorage.getItem(KEY) ?? localStorage.getItem(KEY);
}

/** For when somebody else may be next: which character this was is none of their business. */
export function forgetSelectedAccount(): void {
  sessionStorage.removeItem(KEY);
  localStorage.removeItem(KEY);
}

interface AccountState {
  accounts: Account[];
  account: Account | null;
  isLoading: boolean;
  error: Error | null;
  select: (accountId: string) => void;
}

const AccountContext = createContext<AccountState | null>(null);

export function AccountProvider({ children }: { children: ReactNode }) {
  const isCurrent = useIsCurrent();
  const [selectedId, setSelectedId] = useState(remembered);
  const query = useQuery({
    queryKey: ["accounts"],
    queryFn: () => data(api.GET("/api/accounts")),
  });

  const select = useCallback(
    (accountId: string) => {
      if (!isCurrent()) return; // it would replace the choice of whoever is here now
      sessionStorage.setItem(KEY, accountId);
      localStorage.setItem(KEY, accountId);
      setSelectedId(accountId);
    },
    [isCurrent],
  );

  const value = useMemo(() => {
    const accounts = query.data ?? [];
    return {
      accounts,
      account: accounts.find((a) => a.id === selectedId) ?? accounts[0] ?? null,
      isLoading: query.isPending,
      error: query.error,
      select,
    };
  }, [query.data, query.isPending, query.error, selectedId, select]);

  return <AccountContext value={value}>{children}</AccountContext>;
}

export function useAccounts(): AccountState {
  const state = useContext(AccountContext);
  if (!state) throw new Error("useAccounts needs an AccountProvider");
  return state;
}

/** The current character. Only for components rendered once there is one. */
export function useAccount(): Account {
  const { account } = useAccounts();
  if (!account) throw new Error("No character is selected");
  return account;
}
