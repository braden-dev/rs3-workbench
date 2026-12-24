import { useQueryClient } from "@tanstack/react-query";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type PreviewApproval, type ReconcileReport, type Run } from "../../api/client";
import { useNotify } from "../../state/toasts";

/**
 * Re-reads the guide. Asks first if any ticked step would lose its tick, and sends back exactly
 * what was agreed to. If the guide or the run has changed since, the server refuses and the
 * player has to look again.
 */
export function GuideRefresh({ run }: { run: Run }) {
  const query = useAccountParam();
  const client = useQueryClient();
  const notify = useNotify();
  const refresh = useAction(
    (body: { expected_version: number; approval: PreviewApproval | null }) =>
      data(
        api.POST("/api/quests/runs/{run_id}/refresh-guide", {
          params: { query, path: { run_id: run.id } },
          body,
        }),
      ),
    {
      onSuccess: (report) => {
        client.setQueryData(accountKey(query.account_id, "run", run.id), report.run);
        if (report.applied) notify(describe(report));
      },
    },
  );
  const report = refresh.data;
  if (report?.needs_confirmation) {
    const lost = [...report.removed, ...report.ambiguous].filter((step) => step.was_checked);
    return (
      <div className="panel notice">
        <p>
          The guide has changed, and {lost.length === 1 ? "one step" : `${lost.length} steps`} you
          ticked can&rsquo;t be matched to it:
        </p>
        <ul>
          {lost.map((step, index) => (
            <li key={index}>{step.title}</li>
          ))}
        </ul>
        <div className="actions">
          <button
            type="button"
            disabled={refresh.isPending}
            onClick={() =>
              // The version that was previewed, not whatever the run has reached since.
              refresh.mutate({ expected_version: report.run.version, approval: report.approval })
            }
          >
            Update and untick those
          </button>
          <button type="button" className="quiet" onClick={() => refresh.reset()}>
            Keep my version
          </button>
        </div>
      </div>
    );
  }
  return (
    <button
      type="button"
      className="quiet"
      disabled={refresh.isPending}
      onClick={() => refresh.mutate({ expected_version: run.version, approval: null })}
    >
      {refresh.isPending ? "Checking the wiki…" : "Check for a newer guide"}
    </button>
  );
}

function describe(report: ReconcileReport): string {
  if (report.added.length === 0 && report.removed.length === 0) return "The guide is up to date";
  return `Guide updated: ${report.added.length} steps added, ${report.removed.length} removed`;
}
