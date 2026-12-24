import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createContext,
  useContext,
  useEffect,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { ApiError, type Session } from "../api/client";
import { accessToken } from "../api/token";
import { forgetSelectedAccount } from "./account";

export const SESSION_KEY = ["session"];

interface Identity {
  /** Differs for each one, so no component state outlives the person it belonged to. */
  id: number;
  client: QueryClient;
}

/**
 * Keeps what one person fetched away from the next.
 *
 * Everything on screen comes from one query client, which lasts exactly as long as the page
 * knows that the same person is using it. A refused request, another access token (here or in
 * another tab) or a different name from the server ends that: the client is emptied and
 * replaced, and everything below `IdentityProvider` starts from nothing. Replacing it is what
 * makes late answers harmless, since they arrive at a client that nobody reads any more.
 */
class IdentityStore {
  private token = accessToken.get();
  private identity: Identity = { id: 0, client: this.createClient() };
  private readonly listeners = new Set<() => void>();

  readonly current = (): Identity => this.identity;

  readonly startOver = (): void => {
    this.identity.client.clear();
    forgetSelectedAccount();
    this.token = accessToken.get();
    this.identity = { id: this.identity.id + 1, client: this.createClient() };
    for (const listener of this.listeners) listener();
  };

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** Notices another tab signing in or out, and one that did so while this page was asleep. */
  readonly watchToken = (): (() => void) => {
    const check = () => {
      if (accessToken.get() !== this.token) this.startOver();
    };
    check();
    window.addEventListener("storage", check);
    window.addEventListener("pageshow", check);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      window.removeEventListener("storage", check);
      window.removeEventListener("pageshow", check);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  };

  private createClient(): QueryClient {
    let known: Session | null = null;
    const isCurrent = () => this.identity.client === client;
    const onError = (error: Error) => {
      // Before anyone is known a refusal only means that they still have to sign in.
      const isRefused = error instanceof ApiError && error.isSignedOut;
      if (isRefused && known && isCurrent()) this.startOver();
    };
    const client: QueryClient = new QueryClient({
      queryCache: new QueryCache({
        onError,
        onSuccess: (result, query) => {
          if (query.queryKey[0] !== SESSION_KEY[0] || !isCurrent()) return;
          const session = result as Session;
          const isSame =
            !known ||
            (known.principal_id === session.principal_id && known.is_admin === session.is_admin);
          known = session;
          if (!isSame) this.startOver();
        },
      }),
      mutationCache: new MutationCache({ onError }),
      defaultOptions: {
        queries: {
          staleTime: 30_000,
          // Only an unreachable server is worth asking again; its answers are final.
          retry: (failures, error) =>
            failures < 2 && error instanceof ApiError && error.code === "offline",
        },
      },
    });
    return client;
  }
}

const StartOverContext = createContext<(() => void) | null>(null);

export function IdentityProvider({ children }: { children: ReactNode }) {
  const [store] = useState(() => new IdentityStore());
  const { id, client } = useSyncExternalStore(store.subscribe, store.current);
  useEffect(() => store.watchToken(), [store]);
  return (
    <StartOverContext value={store.startOver}>
      <QueryClientProvider key={id} client={client}>
        {children}
      </QueryClientProvider>
    </StartOverContext>
  );
}

/** Drops everything fetched so far and asks the server again who this is. */
export function useStartOver(): () => void {
  const startOver = useContext(StartOverContext);
  if (!startOver) throw new Error("useStartOver needs an IdentityProvider");
  return startOver;
}
