import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type Run } from "../../api/client";
import { Empty, Field } from "../../ui/bits";
import { useSettled } from "../../ui/format";

interface Props {
  /** The active run, which a new one can either pause or hang off as a detour. */
  parent: Run | null;
  onDone: (run: Run) => void;
  onCancel?: () => void;
}

const PROGRESS = { COMPLETED: "Completed", STARTED: "Started", NOT_STARTED: "" } as const;

export function Launcher({ parent, onDone, onCancel }: Props) {
  const query = useAccountParam();
  const [text, setText] = useState("");
  const [asDetour, setAsDetour] = useState(false);
  const q = useSettled(text.trim());
  const quests = useQuery({
    queryKey: accountKey(query.account_id, "quests", q),
    queryFn: () => data(api.GET("/api/quests", { params: { query: { ...query, q } } })),
  });
  const detourOf = asDetour ? parent : null;

  const launch = useAction(
    (quest: string) =>
      data(
        api.POST("/api/quests/launch", {
          params: { query },
          body: {
            quest,
            parent_run_id: detourOf?.id ?? null,
            expected_version: detourOf?.version ?? null,
          },
        }),
      ),
    { onSuccess: onDone },
  );
  const startPlain = useAction(
    (title: string) =>
      data(api.POST("/api/runs", { params: { query }, body: { title, steps: [] } })),
    { onSuccess: onDone },
  );
  const isBusy = launch.isPending || startPlain.isPending;

  return (
    <section className="panel">
      <header className="panel-head">
        <h2>Start a run</h2>
        {onCancel && (
          <button type="button" className="quiet" onClick={onCancel}>
            Cancel
          </button>
        )}
      </header>
      <Field label="Quest">
        <input
          type="search"
          value={text}
          placeholder="Search quests"
          onChange={(event) => setText(event.target.value)}
        />
      </Field>
      {parent && (
        <div className="choices">
          <label>
            <input type="checkbox" checked={asDetour} onChange={(e) => setAsDetour(e.target.checked)} />
            As a detour from {parent.title}
          </label>
        </div>
      )}
      {launch.isPending && <p className="empty">Opening {launch.variables}…</p>}
      <ul className="results">
        {quests.data?.map((quest) => (
          <li key={quest.name}>
            <button type="button" disabled={isBusy} onClick={() => launch.mutate(quest.page)}>
              {quest.name}
              <small>
                {[
                  quest.difficulty,
                  quest.progress && PROGRESS[quest.progress],
                  quest.progress === "NOT_STARTED" && quest.eligible === false && "Can't start yet",
                  !quest.has_guide && "Guide is fetched from the wiki",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
            </button>
          </li>
        ))}
        {q !== "" && (
          <li>
            <button type="button" disabled={isBusy || asDetour} onClick={() => startPlain.mutate(q)}>
              Start &ldquo;{q}&rdquo; as a plain run
              <small>No checklist, but pins and detours work</small>
            </button>
          </li>
        )}
      </ul>
      {quests.data?.length === 0 && q === "" && (
        <Empty>
          No quests are saved yet. Load the sample data in settings, sync this character, or type a
          quest&rsquo;s exact name.
        </Empty>
      )}
      {quests.data?.length === 0 && q !== "" && (
        <button type="button" disabled={isBusy} onClick={() => launch.mutate(q)}>
          Look for a &ldquo;{q}&rdquo; guide on the wiki
        </button>
      )}
    </section>
  );
}
