import { useRun, useRuns } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";

/**
 * The run on screen: the one that was opened, or else the active one.
 *
 * The only place that decides this. The Run tab, the Ask bar and "Get it as a detour" all use
 * it, so a question or a detour is always about the run the player is looking at.
 */
export function useDisplayedRun() {
  const { runId } = useWorkspace();
  const runs = useRuns();
  const id = runId ?? runs.data?.find((run) => run.status === "active")?.id ?? null;
  const query = useRun(id);
  return {
    id,
    run: query.data ?? null,
    error: query.error,
    /** False until it is settled which run that is, or that there is none. */
    isKnown: runId !== null || runs.data !== undefined,
    runs,
  };
}
