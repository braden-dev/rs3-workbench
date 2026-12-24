import { useState } from "react";
import { useWorkspace } from "../../state/workspace";
import { Pending } from "../../ui/bits";
import { useDisplayedRun } from "./displayedRun";
import { Launcher } from "./Launcher";
import { RunList } from "./RunList";
import { RunView } from "./RunView";

export function RunTab() {
  const { id: shownId, run, error, runs } = useDisplayedRun();
  const { openRun } = useWorkspace();
  const [isLaunching, setLaunching] = useState(false);

  if (!runs.data) return <Pending error={runs.error} onRetry={() => void runs.refetch()} />;
  const others = runs.data.filter((other) => other.id !== shownId);
  const isLauncherOpen = isLaunching || shownId === null;
  return (
    <>
      {shownId !== null &&
        (run ? (
          // Keyed, so that an open form or a guide preview never carries over to another run.
          <RunView key={run.id} run={run} />
        ) : (
          <Pending error={error} onRetry={() => openRun(null)} />
        ))}
      {others.length > 0 && <RunList runs={others} />}
      {isLauncherOpen ? (
        <Launcher
          parent={run?.status === "active" ? run : null}
          onDone={(started) => {
            setLaunching(false);
            openRun(started.id);
          }}
          onCancel={shownId === null ? undefined : () => setLaunching(false)}
        />
      ) : (
        <button type="button" onClick={() => setLaunching(true)}>
          Start another run
        </button>
      )}
    </>
  );
}
