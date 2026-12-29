import { useState } from "react";
import { ProposalPreview, useProposalPreview } from "../notes/ProposalPreview";
import { api, data, type ActionProposal, type ExecutionResult } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { Icon } from "../../ui/icons";

/** Something the AI would do. Only the player's own click does it, and can take it back. */
export function Proposal({
  proposal,
  outcome,
}: {
  proposal: ActionProposal;
  /** What was done with it in an earlier visit. */
  outcome: ExecutionResult | undefined;
}) {
  const query = useAccountParam();
  const notify = useNotify();
  const { openRun, openNote, noteId } = useWorkspace();
  const [dismissed, setDismissed] = useState(false);
  const isNote = proposal.proposal_type.endsWith("_note");
  const onSuccess = (result: ExecutionResult) => {
    const version = result.post_apply_version;
    notify(result.message, result.note_id && version ? () => undo.mutate(version) : undefined);
    if (
      result.note_id &&
      result.operation === "undo" &&
      proposal.proposal_type === "create_note" &&
      noteId === result.note_id
    )
      openNote(null);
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

  const { before, canApply } = useProposalPreview(proposal, !!last || dismissed);
  if (dismissed) return null;
  return (
    <div className={isNote ? "proposal note-proposal" : "proposal"}>
      <Icon name="sparkles" />
      <span>{proposal.summary}</span>
      {isNote && !last && <ProposalPreview proposal={proposal} before={before} />}
      {isNote && !last && (
        <button disabled={apply.isPending} onClick={() => setDismissed(true)}>
          Dismiss
        </button>
      )}
      {last?.operation === "undo" ? (
        <small>Undone</small>
      ) : last ? (
        <>
          <small>Applied</small>
          {last.note_id && <button onClick={() => openNote(last.note_id!)}>Open note</button>}
          {undoVersion != null && (
            <button
              type="button"
              disabled={undo.isPending}
              onClick={() => undo.mutate(undoVersion)}
            >
              Undo
            </button>
          )}
        </>
      ) : (
        <button
          type="button"
          className="primary-action"
          disabled={apply.isPending || !canApply}
          onClick={() => apply.mutate()}
        >
          Apply
        </button>
      )}
    </div>
  );
}
