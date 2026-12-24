import {
  MutationCache,
  QueryCache,
  QueryClient,
  QueryClientProvider,
  useMutation,
  type UseMutationOptions,
} from "@tanstack/react-query";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { ApiError, type Session } from "../api/client";
import { accessToken, activeTarget } from "../api/token";
import { isDesktop } from "../desktop/bridge";
import { forgetSelectedAccount } from "./account";

export const SESSION_KEY = ["session"];

interface Identity {
  /** Only ever goes up, so no component state outlives the person it belonged to. */
  id: number;
  client: QueryClient;
}

/**
 * Keeps what one person fetched away from the next.
 *
 * Everything on screen comes from one query client, which lasts exactly as long as the page
 * knows that the same person is using it. A refused request, another access token (here or in
 * another tab), a different name from the server or, in the desktop app, another server ends
 * that: the client is emptied and replaced, and everything below `IdentityProvider` starts from
 * nothing. Replacing it is what makes late answers harmless, since they arrive at a client that
 * nobody reads any more.
 *
 * What a late answer sets off is another matter: a follow-up request would go to whichever server
 * is in use by then, with its token. `useWorkbenchMutation` and `useIsCurrent` are for that.
 */
class IdentityStore {
  private token = accessToken.get();
  private target = activeTarget.get();
  private identity: Identity = { id: 0, client: this.createClient() };
  private readonly listeners = new Set<() => void>();

  readonly current = (): Identity => this.identity;

  /** Whether this one still is who the next request would be made for. */
  readonly isCurrent = (id: number): boolean => id === this.identity.id && this.isUnchanged();

  /** Another tab can have changed the token before this one is told. */
  private readonly isUnchanged = (): boolean =>
    accessToken.get() === this.token && activeTarget.get() === this.target;

  readonly startOver = (): void => {
    this.identity.client.clear();
    forgetSelectedAccount();
    this.token = accessToken.get();
    this.target = activeTarget.get();
    this.identity = { id: this.identity.id + 1, client: this.createClient() };
    for (const listener of this.listeners) listener();
  };

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** Notices another tab signing in or out, and one that did so while this page was asleep.
   * And the desktop app switching to another server, even if neither needs a token. */
  readonly watchToken = (): (() => void) => {
    const check = () => {
      if (!this.isUnchanged()) this.startOver();
    };
    check();
    const stopWatchingTarget = activeTarget.subscribe(check);
    window.addEventListener("storage", check);
    window.addEventListener("pageshow", check);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      stopWatchingTarget();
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
        mutations: { ...whateverTheNetwork },
        queries: {
          ...whateverTheNetwork,
          refetchOnReconnect: true, // which that would turn off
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

/**
 * A browser that says it's offline has its requests wait until it isn't. The desktop app's go to
 * the app itself, and from there perhaps no further than this computer, so they never wait.
 */
const whateverTheNetwork = isDesktop ? ({ networkMode: "always" } as const) : {};

interface IdentityState {
  startOver: () => void;
  /** For the identity that the asking component was rendered for. */
  isCurrent: () => boolean;
}

const IdentityContext = createContext<IdentityState | null>(null);

export function IdentityProvider({ children }: { children: ReactNode }) {
  const [store] = useState(() => new IdentityStore());
  const { id, client } = useSyncExternalStore(store.subscribe, store.current);
  useEffect(() => store.watchToken(), [store]);
  const state = useMemo(
    () => ({ startOver: store.startOver, isCurrent: () => store.isCurrent(id) }),
    [store, id],
  );
  return (
    <IdentityContext value={state}>
      <QueryClientProvider key={id} client={client}>
        {children}
      </QueryClientProvider>
    </IdentityContext>
  );
}

function useIdentity(): IdentityState {
  const state = useContext(IdentityContext);
  if (!state) throw new Error("This needs an IdentityProvider");
  return state;
}

/** Drops everything fetched so far and asks the server again who this is. */
export const useStartOver = (): (() => void) => useIdentity().startOver;

/**
 * Says whether the person and the server that this component was rendered for are still the ones
 * in use. Ask after every `await`, before sending or storing anything more on their behalf.
 */
export const useIsCurrent = (): (() => boolean) => useIdentity().isCurrent;

/**
 * `useMutation` for anything sent to the workbench. Once another identity has taken over, one that
 * was still waiting isn't sent, and one that was under way ends without calling anything back.
 *
 * A callback that awaits something has to ask `useIsCurrent` itself before it goes on.
 */
export function useWorkbenchMutation<Output, Input = void>(
  options: UseMutationOptions<Output, Error, Input>,
) {
  const isCurrent = useIsCurrent();
  const { mutationFn, onMutate, onSuccess, onError, onSettled } = options;
  return useMutation<Output, Error, Input>({
    ...options,
    mutationFn: async (input, context) => {
      if (!isCurrent()) throw new Error("Meant for an earlier identity");
      return mutationFn!(input, context);
    },
    onMutate: (...args) => (isCurrent() ? onMutate?.(...args) : undefined),
    onSuccess: (...args) => (isCurrent() ? onSuccess?.(...args) : undefined),
    onError: (...args) => (isCurrent() ? onError?.(...args) : undefined),
    onSettled: (...args) => (isCurrent() ? onSettled?.(...args) : undefined),
  });
}
