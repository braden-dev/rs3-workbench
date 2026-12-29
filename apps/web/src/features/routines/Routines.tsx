import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type CSSProperties } from "react";
import { accountKey, useAccountParam, useAction } from "../../api/hooks";
import { api, data, type Routine, type RoutineBoard } from "../../api/client";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { Field, Pending, Progress } from "../../ui/bits";
import { capitalise, formatCountdown, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";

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
        <small>Resets in {formatCountdown(board.resets_at, now)}</small>
      </header>
      <div className="progress">
        <Progress value={done} max={board.routines.length} label={`${capitalise(board.cadence)} routines done`} />
        <span>
          {done} of {board.routines.length} done
        </span>
      </div>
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
        style={{ "--share": Math.min(1, routine.count / routine.target_count) } as CSSProperties}
        title={isDone ? "Start over" : "Add one"}
        disabled={setCount.isPending}
        aria-label={`${routine.title}: ${routine.count} of ${routine.target_count} done`}
        // One tap adds one; a tap on a finished routine starts it over.
        onClick={() => setCount.mutate(isDone ? 0 : routine.count + 1)}
      >
        {isDone ? <Icon name="check" size={18} /> : `${routine.count}/${routine.target_count}`}
      </button>
      <div className="routine-body">
        {routine.wiki_page ? (
          <WikiLink url={wikiUrl(routine.wiki_page)} about={routine.title} className="routine-link">
            <span>{routine.title}</span>
            <Icon name="book" />
          </WikiLink>
        ) : (
          <span>{routine.title}</span>
        )}
        {(routine.note || routine.requirement) && (
          <small>
            {[routine.note, routine.requirement && `Needs ${routine.requirement}`].filter(Boolean).join(" · ")}
          </small>
        )}
      </div>
      {routine.is_custom && (
        <button
          type="button"
          className="icon-button quiet"
          aria-label={`Remove ${routine.title}`}
          title="Remove"
          disabled={remove.isPending}
          onClick={() => remove.mutate()}
        >
          <Icon name="x" />
        </button>
      )}
    </li>
  );
}

function AddRoutine({ cadence }: { cadence: RoutineBoard["cadence"] }) {
  const query = useAccountParam();
  const [title, setTitle] = useState("");
  const [details, setDetails] = useState(false);
  const [note, setNote] = useState("");
  const [wiki, setWiki] = useState("");
  const [target, setTarget] = useState("1");
  const add = useAction(
    () =>
      data(
        api.POST("/api/routines", {
          params: { query },
          body: { title, cadence, target_count: Number(target), note, wiki_page: wiki.trim() },
        }),
      ),
    { onSuccess: () => {
      setTitle("");
      setDetails(false);
      setNote("");
      setWiki("");
      setTarget("1");
    } },
  );
  return (
    <form
      className="add-routine"
      onSubmit={(event) => {
        event.preventDefault();
        if (title.trim()) add.mutate();
      }}
    >
      <div className="add-row">
        <input
          aria-label={`New ${cadence} routine`}
          placeholder={`Add a ${cadence} routine`}
          maxLength={120}
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
        <button type="button" className="quiet" aria-expanded={details}
          onClick={() => setDetails(!details)}>Details</button>
        <button type="submit" disabled={add.isPending || !title.trim()}>
          Add
        </button>
      </div>
      <div className="routine-details" hidden={!details}>
        <Field label="Note">
          <input maxLength={300} value={note} onChange={(e) => setNote(e.target.value)} />
        </Field>
        <Field label="Wiki page">
          <input maxLength={200} placeholder="Page title or runescape.wiki URL"
            value={wiki} onChange={(e) => setWiki(e.target.value)} />
        </Field>
        <Field label="Target count">
          <input type="number" min={1} max={100} required value={target}
            onInvalid={() => setDetails(true)} onChange={(e) => setTarget(e.target.value)} />
        </Field>
      </div>
    </form>
  );
}
