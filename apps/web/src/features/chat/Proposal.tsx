import { api, data, type ActionProposal, type ExecutionResult } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { Icon } from "../../ui/icons";

/** Something the AI would do. Only the player's own click does it, and can take it back. */
export function Proposal({ proposal, outcome }: {
  proposal: ActionProposal;
  /** What was done with it in an earlier visit. */
  outcome: ExecutionResult | undefined;
}) {
  const query = useAccountParam();
  const notify = useNotify();
  const { openRun } = useWorkspace();
  const onSuccess = (result: ExecutionResult) => {
    notify(result.message);
    if (result.run_id) openRun(result.run_id);
  };
  const apply = useAction(
    () => data(api.POST("/api/proposals/apply", { params: { query }, body: proposal })),
    { onSuccess },
  );
  const undo = useAction(
    (post_apply_version: number) =>
      data(
        api.POST("/api/proposals/undo", {
          params: { query },
          // The version it was left at when applied, never the latest one: if anything has
          // changed since, the server must be able to tell, and refuse.
          body: { proposal_id: proposal.id, post_apply_version },
        }),
      ),
    { onSuccess },
  );
  const last = undo.data ?? apply.data ?? outcome;
  const undoVersion = last?.post_apply_version;

  return (
    <div className="proposal">
      <Icon name="sparkles" />
      <span>{proposal.summary}</span>
      {last?.operation === "undo" ? (
        <small>Undone</small>
      ) : last ? (
        <>
          <small>Applied</small>
          {undoVersion != null && (
            <button type="button" disabled={undo.isPending} onClick={() => undo.mutate(undoVersion)}>
              Undo
            </button>
          )}
        </>
      ) : (
        <button
          type="button"
          className="primary-action"
          disabled={apply.isPending}
          onClick={() => apply.mutate()}
        >
          Apply
        </button>
      )}
    </div>
  );
}
