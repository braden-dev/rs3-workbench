import { useEffect } from "react";
import { useWorkspace } from "../../state/workspace";
import { Pending, Segmented } from "../../ui/bits";
import { useDisplayedRun } from "./displayedRun";
import { Launcher } from "./Launcher";
import { RunList } from "./RunList";
import { RunView } from "./RunView";

export function RunTab() {
  const { id: shownId, run, error, runs } = useDisplayedRun();
  const { openRun, isBrowsing, setBrowsing, rememberRun } = useWorkspace();
  useEffect(() => {
    rememberRun(shownId);
  }, [rememberRun, shownId]);

  if (!runs.data) return <Pending error={runs.error} onRetry={() => void runs.refetch()} />;
  const others = runs.data.filter((other) => other.id !== shownId);
  const launcher = (
    <Launcher
      parent={run?.status === "active" ? run : null}
      onDone={(started) => openRun(started.id)}
    />
  );
  if (shownId === null) {
    return (
      <>
        {others.length > 0 && <RunList title="Pick up where you left off" runs={others} />}
        {launcher}
      </>
    );
  }
  const isActive = !run || run.status === "active";
  return (
    <>
      <Segmented
        label="Run or quests"
        value={isBrowsing ? "browse" : "run"}
        onChange={(view) => setBrowsing(view === "browse")}
        options={[
          { id: "run", label: isActive ? "Active Run" : "Open Run", icon: "map-pin" },
          { id: "browse", label: "Browse Quests", icon: "scroll" },
        ]}
      />
      {isBrowsing ? (
        launcher
      ) : (
        <>
          {run ? (
            // Keyed, so that an open form or a guide preview never carries over to another run.
            <RunView key={run.id} run={run} />
          ) : (
            <Pending error={error} onRetry={() => openRun(null)} />
          )}
          {others.length > 0 && <RunList title="Other runs" runs={others} />}
        </>
      )}
    </>
  );
}
