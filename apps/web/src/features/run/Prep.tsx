import { useQuery } from "@tanstack/react-query";
import { accountKey, useAccountParam } from "../../api/hooks";
import { api, data, type ItemNeed, type Run } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { RequirementItem, StatusChip, WikiLink } from "../../ui/bits";

/** What a quest run needs, checked against the current character. */
function usePrep(runId: string) {
  const query = useAccountParam();
  return useQuery({
    queryKey: accountKey(query.account_id, "prep", runId),
    queryFn: () =>
      data(
        api.GET("/api/quests/runs/{run_id}/prep", {
          params: { query, path: { run_id: runId } },
        }),
      ),
  }).data;
}

export function Prep({ run }: { run: Run }) {
  const prep = usePrep(run.id);
  if (!prep) return null;
  return (
    <details className="panel prep" open={run.steps_checked === 0}>
      <summary>
        <h2>Before you go</h2>
        <StatusChip status={prep.status} />
      </summary>
      <p className="muted">
        {[prep.start, prep.difficulty, prep.length].filter(Boolean).join(" · ")}{" "}
        <WikiLink url={prep.url} />
      </p>
      {prep.warn_combat && (
        <p className="risk risk-warn">
          Hardcore: this quest has fights. Check each one below before you start it.
        </p>
      )}
      <ul className="requirements">
        {prep.requirements.map((check) => (
          <RequirementItem key={check.label} check={check} />
        ))}
      </ul>
      {prep.items.length > 0 && (
        <>
          <h3>Items</h3>
          <ul className="needs">
            {prep.items.map((item) => (
              <NeededItem key={item.text} item={item} />
            ))}
          </ul>
        </>
      )}
      {prep.kills.length > 0 && (
        <>
          <h3>Fights</h3>
          <ul>
            {prep.kills.map((kill) => (
              <li key={kill}>{kill}</li>
            ))}
          </ul>
        </>
      )}
      {prep.recommended.length > 0 && (
        <details>
          <summary>Recommended ({prep.recommended.length})</summary>
          <ul>
            {prep.recommended.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      )}
    </details>
  );
}

/** What the next unfinished part of the guide needs, so it can be fetched on the way. */
export function BringNext({ run, section }: { run: Run; section: string }) {
  const sections = usePrep(run.id)?.sections ?? [];
  const here = sections.findIndex((part) => part.title === section);
  if (here < 0) return null;
  const next = sections.slice(here + 1).find((part) => part.items.length > 0 && !part.is_done);
  if (!next) return null;
  return (
    <p>
      Bring for {next.title}: {next.items.map((item) => item.text).join(", ")}
    </p>
  );
}

function NeededItem({ item }: { item: ItemNeed }) {
  const { inspect } = useWorkspace();
  if (!item.is_entity) return <li>{item.text}</li>;
  return (
    <li>
      <button
        type="button"
        className="link"
        onClick={() => inspect({ kind: "item", name: item.name, quantity: item.quantity })}
      >
        {item.text}
      </button>
    </li>
  );
}
