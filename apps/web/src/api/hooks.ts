import { hashKey, useIsMutating, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useAccount } from "../state/account";
import { useWorkbenchMutation } from "../state/identity";
import { useNotify } from "../state/toasts";
import {
  ApiError,
  api,
  data,
  type MapSpot,
  type PlaceCard,
  type Run,
  type SyncStatus,
  type WikiArticle,
} from "./client";

/** Everything cached for one character lives under this prefix. */
export const accountKey = (accountId: string, ...rest: unknown[]) => ["account", accountId, ...rest];

/** `account_id` for the query string, spelled out on every request. */
export function useAccountParam() {
  return { account_id: useAccount().id };
}

export function useRuns() {
  const query = useAccountParam();
  return useQuery({
    queryKey: accountKey(query.account_id, "runs"),
    queryFn: () => data(api.GET("/api/runs", { params: { query } })),
  });
}

export function useRun(runId: string | null) {
  const query = useAccountParam();
  return useQuery({
    queryKey: accountKey(query.account_id, "run", runId),
    queryFn: () =>
      data(api.GET("/api/runs/{run_id}", { params: { query, path: { run_id: runId ?? "" } } })),
    enabled: runId !== null,
  });
}

/** The whole catalogue, fetched once: whatever changes it also drops it from the cache. */
export function useQuests() {
  const query = useAccountParam();
  return useQuery({
    queryKey: accountKey(query.account_id, "quests"),
    queryFn: () => data(api.GET("/api/quests", { params: { query } })),
    staleTime: 10 * 60_000,
  });
}

/** Items by name or alias. Knows nothing until there is something to look for. */
export function useItemSearch(q: string) {
  return useQuery({
    queryKey: ["item-search", q],
    queryFn: () => data(api.GET("/api/items/search", { params: { query: { q } } })),
    enabled: q !== "",
  });
}

/** Whether an article was edited since the other, or else fetched since then: a change to a template
 * leaves the revision as it is. */
function isNewer(one: WikiArticle, other: WikiArticle) {
  if (one.revid && other.revid && one.revid !== other.revid) return one.revid > other.revid;
  return Date.parse(one.fetched_at) > Date.parse(other.fetched_at);
}

/** An article to read here. Its HTML goes through `features/wiki/sanitise.ts` before it is shown. */
export function useWikiArticle(title: string) {
  const client = useQueryClient();
  return useQuery({
    queryKey: ["wiki", title],
    queryFn: async () => {
      const article = await data(api.GET("/api/wiki/page", { params: { query: { title } } }));
      if (article.page === title) return article;
      // It was asked for by another name, but its own links use this one. By now it can also have
      // been read, or be on its way, under that. Such an answer is never replaced by an older one.
      const itself = ["wiki", article.page];
      const known = client.getQueryData<WikiArticle>(itself);
      if (known && isNewer(known, article)) return known;
      if (!client.isFetching({ queryKey: itself, exact: true })) {
        client.setQueryData(itself, article);
      }
      return article;
    },
    staleTime: 10 * 60_000,
  });
}

/**
 * Ways to get an item. While another quantity of it is on its way, what was found for the last one
 * stays (`isPlaceholderData`). That never holds for another item, or for another character.
 */
export function useAcquisition(item: string, quantity: number, ancestors: string[]) {
  const { account_id } = useAccountParam();
  const itself = accountKey(account_id, "acquisition", item, ancestors);
  return useQuery({
    queryKey: [...itself, quantity],
    placeholderData: (previous, query) =>
      query && hashKey(query.queryKey.slice(0, -1)) === hashKey(itself) ? previous : undefined,
    queryFn: () =>
      data(
        api.GET("/api/items/acquisition", {
          params: { query: { account_id, item, quantity, ancestors } },
        }),
      ),
    enabled: item !== "",
  });
}

/** Where something is, by the name of its wiki page. */
export function usePlace(title: string) {
  const { account_id } = useAccountParam();
  return useQuery({
    queryKey: accountKey(account_id, "place", title),
    queryFn: async () => {
      const query = { account_id, title };
      const card = await data(api.GET("/api/places/resolve", { params: { query } }));
      return card as PlaceCard; // `openapi-fetch` forgets that a point is two numbers
    },
    staleTime: 10 * 60_000,
  });
}

/** Ways to another spot than a place's first, which comes with its own. */
export function useTravelNear(spot: MapSpot | null, text: string) {
  const { account_id } = useAccountParam();
  const { x = 0, y = 0, plane = 0, map_id = 0 } = spot ?? {};
  return useQuery({
    queryKey: accountKey(account_id, "travel-near", x, y, plane, map_id, text),
    queryFn: () =>
      data(
        api.GET("/api/travel/near", {
          params: { query: { account_id, x, y, plane, map_id, text } },
        }),
      ),
    enabled: spot !== null,
  });
}

const SYNC_STATUS_KEY = ["sync-status"];

/** What is saved of the wiki, asked for more often while a sync is running. */
export function useSyncStatus() {
  return useQuery({
    queryKey: SYNC_STATUS_KEY,
    queryFn: () => data(api.GET("/api/sync/status")),
    refetchInterval: ({ state: { data } }) => (data?.running ? 3000 : 60_000),
  });
}

/** Differs whenever anything new has been saved, also by a sync that failed halfway. */
const savedVersion = ({ last_sync, buckets }: SyncStatus) =>
  JSON.stringify([
    last_sync?.finished_at,
    Object.entries(buckets).map(([name, { rows, synced_at }]) => [name, rows, synced_at]),
  ]);

/**
 * Refetches what comes from wiki data after each sync. A download goes on in the background and
 * others start by themselves, so this belongs to the whole app and not to the settings.
 */
export function useRefreshAfterWikiSync() {
  const client = useQueryClient();
  const status = useSyncStatus().data;
  const previous = useRef<SyncStatus>(undefined);
  useEffect(() => {
    const before = previous.current;
    previous.current = status;
    if (!before || !status) return;
    const hasStopped = before.running && !status.running;
    if (!hasStopped && savedVersion(before) === savedVersion(status)) return;
    // Runs keep their own copy of a guide, and reloading one could undo a step just ticked.
    const isAffected = ([scope, , kind]: readonly unknown[]) =>
      scope === "item-search" ||
      scope === "wiki" || (scope === "account" && kind !== "run" && kind !== "runs");
    void client.invalidateQueries({ predicate: ({ queryKey }) => isAffected(queryKey) });
  }, [client, status]);
}

/** A mutation that reports failure in a toast and refreshes this character's data after. */
export function useAction<Input, Output>(
  run: (input: Input) => Promise<Output>,
  options: { onSuccess?: (output: Output, input: Input) => void } = {},
) {
  const client = useQueryClient();
  const notify = useNotify();
  const { id } = useAccount();
  return useWorkbenchMutation({
    mutationFn: run,
    onSuccess: options.onSuccess,
    onError: (error) => notify(error),
    onSettled: () => client.invalidateQueries({ queryKey: accountKey(id) }),
  });
}

/** Reads the character's skills and quests from Jagex. */
export function useSyncStats() {
  const client = useQueryClient();
  const { id: account_id } = useAccount();
  return useAction(
    () => data(api.POST("/api/accounts/{account_id}/sync", { params: { path: { account_id } } })),
    { onSuccess: () => void client.invalidateQueries({ queryKey: ["accounts"] }) },
  );
}

function storeRun(client: QueryClient, accountId: string, run: Run) {
  client.setQueryData(accountKey(accountId, "run", run.id), run);
}

interface RunChange {
  /** Sent with the version the server last confirmed. */
  send: (version: number) => Promise<Run>;
  /** What the run should look like straight away. */
  preview?: (run: Run) => Run;
  onDone?: (result: Run) => void;
}

/**
 * Changes to one run, applied on screen at once and sent one at a time.
 *
 * Queueing matters: ticking two steps quickly would otherwise send the same version twice and
 * the second would be refused. A 409 therefore means a real conflict, and reloads the run.
 */
export function useRunChanges(runId: string) {
  const client = useQueryClient();
  const notify = useNotify();
  const { id: accountId } = useAccount();
  const key = accountKey(accountId, "run", runId);
  const mutationKey = ["run-change", runId];
  const pending = useIsMutating({ mutationKey });

  const mutation = useWorkbenchMutation({
    mutationKey,
    scope: { id: `run-change:${runId}` },
    mutationFn: ({ send }: RunChange) => {
      const current = client.getQueryData<Run>(key);
      if (!current) throw new Error("This run is no longer loaded");
      return send(current.version);
    },
    onMutate: async ({ preview }) => {
      await client.cancelQueries({ queryKey: key });
      if (preview) client.setQueryData<Run>(key, (run) => run && preview(run));
    },
    onSuccess: (result, { onDone }) => {
      const hasMoreQueued = client.isMutating({ mutationKey }) > 1;
      if (result.id === runId && hasMoreQueued) {
        // Keep the previews of queued changes; they need only the new version.
        client.setQueryData<Run>(key, (run) => run && { ...run, version: result.version });
      } else {
        storeRun(client, accountId, result);
      }
      onDone?.(result);
    },
    onError: (error) => {
      const isStale = error instanceof ApiError && error.code === "stale_version";
      notify(isStale ? "This run changed somewhere else. Showing the latest version." : error);
      // Awaited, so that the next queued change goes out with the reloaded version.
      return client.invalidateQueries({ queryKey: key });
    },
    onSettled: () => {
      if (client.isMutating({ mutationKey }) > 1) return;
      void client.invalidateQueries({ queryKey: accountKey(accountId, "runs") });
      void client.invalidateQueries({ queryKey: accountKey(accountId, "prep") });
      void client.invalidateQueries({ queryKey: accountKey(accountId, "run"), refetchType: "none" });
    },
  });
  return { change: mutation.mutate, isBusy: pending > 0 };
}
