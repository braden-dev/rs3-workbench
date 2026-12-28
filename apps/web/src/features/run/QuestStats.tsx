import type { ReactNode } from "react";
import { useSyncStats } from "../../api/hooks";
import type { Quest } from "../../api/client";
import { useAccount } from "../../state/account";
import { Progress } from "../../ui/bits";
import { formatNumber, formatPercent } from "../../ui/format";
import { questState } from "./quests";

/** How far this character is. Always about every quest, whatever the list is filtered to. */
export function QuestStats({ quests, isSynced }: { quests: Quest[]; isSynced: boolean }) {
  const states = quests.map(questState);
  const count = (state: string) => states.filter((other) => other === state).length;
  const done = count("done");
  return (
    <dl className="stats">
      <Stat label="Quest Points" kind="qp">
        <QuestPoints />
      </Stat>
      <Stat label="Completed" kind="done">
        {isSynced ? (
          <>
            {done} <small>{formatPercent(done, quests.length)}</small>
          </>
        ) : (
          "–"
        )}
      </Stat>
      <Stat label="Ready to start" kind="ready">
        {isSynced ? count("ready") : "–"}
      </Stat>
      <Stat label="In progress" kind="started">
        {isSynced ? count("started") : "–"}
      </Stat>
    </dl>
  );
}

function Stat({ label, kind, children }: { label: string; kind: string; children: ReactNode }) {
  return (
    <div className={`stat stat-${kind}`}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function QuestPoints() {
  const { qp, qp_max } = useAccount();
  const sync = useSyncStats();
  if (qp == null) {
    return (
      <button type="button" className="link" disabled={sync.isPending} onClick={() => sync.mutate(undefined)}>
        {sync.isPending ? "Syncing…" : "Sync for QP"}
      </button>
    );
  }
  return (
    <>
      {formatNumber(qp)}
      {qp_max != null && (
        <>
          <small> / {formatNumber(qp_max)}</small>
          <Progress value={qp} max={qp_max} label="Quest points" />
        </>
      )}
    </>
  );
}
