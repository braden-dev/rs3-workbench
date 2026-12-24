import { useIsMutating, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useAccount } from "../state/account";
import { useWorkbenchMutation } from "../state/identity";
import { useNotify } from "../state/toasts";
import { ApiError, api, data, type Run } from "./client";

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

export function useAcquisition(item: string, quantity: number, ancestors: string[]) {
  const { account_id } = useAccountParam();
  return useQuery({
    queryKey: accountKey(account_id, "acquisition", item, quantity, ancestors),
    queryFn: () =>
      data(
        api.GET("/api/items/acquisition", {
          params: { query: { account_id, item, quantity, ancestors } },
        }),
      ),
    enabled: item !== "",
  });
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
