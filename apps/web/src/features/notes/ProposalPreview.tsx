import type { ActionProposal } from "../../api/client";
import { useNote, type Draft, type Note } from "./hooks";

export function useProposalPreview(proposal: ActionProposal, hidden: boolean) {
  const rewrite = proposal.proposal_type === "rewrite_note";
  const before = useNote(rewrite && !hidden ? String(proposal.payload.note_id) : null);
  return {
    before: before.data,
    canApply: !rewrite || (!!before.data && before.data.version === proposal.expected_version),
  };
}

function lines(steps: Draft[]) {
  return steps
    .map((s) =>
      [
        s.checked ? "☑" : "☐",
        s.kind,
        s.label,
        s.target_key && s.target_key !== s.label ? "→ " + s.target_key : "",
        s.target_level ? "level " + s.target_level : "",
        s.target_xp ? s.target_xp + " XP" : "",
        s.wishlist_item_id ? "wishlist " + s.wishlist_item_id : "",
      ]
        .filter(Boolean)
        .join(" "),
    )
    .join("\n");
}

export function ProposalPreview({ proposal, before }: { proposal: ActionProposal; before?: Note }) {
  const { title, body_md, steps, pinned } = proposal.payload as {
    title?: string;
    body_md?: string;
    steps?: Draft[];
    pinned?: boolean;
  };
  const rewrite = proposal.proposal_type === "rewrite_note";
  if (rewrite && (!before || before.version !== proposal.expected_version)) {
    return <p className="notice">The original version is unavailable. Ask for a new draft.</p>;
  }
  return (
    <div className="note-diff">
      {rewrite && before && (
        <>
          <strong>Before</strong>
          <pre>{[before.title, before.body_md, lines(before.steps)].join("\n")}</pre>
        </>
      )}
      <strong>
        {rewrite
          ? "After"
          : proposal.proposal_type === "add_to_note"
            ? "Additions"
            : pinned
              ? "New pinned note"
              : "New note"}
      </strong>
      <pre>
        {[
          title ?? before?.title,
          body_md ?? before?.body_md,
          lines(steps ?? before?.steps ?? []),
        ].join("\n")}
      </pre>
    </div>
  );
}
