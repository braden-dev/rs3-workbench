import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type Routine, type RoutineBoard } from "../../api/client";
import { Pending } from "../../ui/bits";
import { capitalise, formatCountdown, useNow } from "../../ui/format";

export function Routines() {
  const query = useAccountParam();
  const boards = useQuery({
    queryKey: accountKey(query.account_id, "routines"),
    queryFn: () => data(api.GET("/api/routines", { params: { query } })),
  });
  if (!boards.data) return <Pending error={boards.error} onRetry={() => void boards.refetch()} />;
  return (
    <div className="boards">
      {boards.data.map((board) => (
        <Board key={board.cadence} board={board} />
      ))}
    </div>
  );
}

function Board({ board }: { board: RoutineBoard }) {
  const now = useNow(30_000);
  const done = board.routines.filter((r) => r.count >= r.target_count).length;
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>{capitalise(board.cadence)}</h2>
        <small>
          {done} of {board.routines.length} done · resets in {formatCountdown(board.resets_at, now)}
        </small>
      </header>
      <ul className="routines">
        {board.routines.map((routine) => (
          <RoutineRow key={routine.id} routine={routine} resetKey={board.reset_key} />
        ))}
      </ul>
      <AddRoutine cadence={board.cadence} />
    </section>
  );
}

function RoutineRow({ routine, resetKey }: { routine: Routine; resetKey: string }) {
  const query = useAccountParam();
  const client = useQueryClient();
  const params = { query, path: { routine_id: routine.id } };
  const isDone = routine.count >= routine.target_count;

  const setCount = useAction(
    (count: number) =>
      data(api.PUT("/api/routines/{routine_id}/progress", { params, body: { count, reset_key: resetKey } })),
    {
      onSuccess: (saved) =>
        client.setQueryData<RoutineBoard[]>(accountKey(query.account_id, "routines"), (boards) =>
          boards?.map((board) => ({
            ...board,
            routines: board.routines.map((r) => (r.id === saved.id ? saved : r)),
          })),
        ),
    },
  );
  const remove = useAction(() => data(api.DELETE("/api/routines/{routine_id}", { params })));

  return (
    <li className={isDone ? "routine routine-done" : "routine"}>
      <button
        type="button"
        className="tally"
        disabled={setCount.isPending}
        aria-label={`${routine.title}: ${routine.count} of ${routine.target_count} done`}
        // One tap adds one; a tap on a finished routine starts it over.
        onClick={() => setCount.mutate(isDone ? 0 : routine.count + 1)}
      >
        {isDone ? "✓" : `${routine.count}/${routine.target_count}`}
      </button>
      <div>
        <span>{routine.title}</span>
        <small>
          {[routine.note, routine.requirement && `Needs ${routine.requirement}`].filter(Boolean).join(" · ")}
        </small>
      </div>
      {routine.is_custom && (
        <button type="button" className="quiet" disabled={remove.isPending} onClick={() => remove.mutate()}>
          Remove
        </button>
      )}
    </li>
  );
}

function AddRoutine({ cadence }: { cadence: RoutineBoard["cadence"] }) {
  const query = useAccountParam();
  const [title, setTitle] = useState("");
  const add = useAction(
    () =>
      data(
        api.POST("/api/routines", { params: { query }, body: { title, cadence, target_count: 1, note: "" } }),
      ),
    { onSuccess: () => setTitle("") },
  );
  return (
    <form
      className="add-row"
      onSubmit={(event) => {
        event.preventDefault();
        if (title.trim()) add.mutate();
      }}
    >
      <input
        aria-label={`New ${cadence} routine`}
        placeholder={`Add your own ${cadence} routine`}
        maxLength={120}
        value={title}
        onChange={(event) => setTitle(event.target.value)}
      />
      <button type="submit" disabled={add.isPending || !title.trim()}>
        Add
      </button>
    </form>
  );
}
