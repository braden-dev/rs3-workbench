import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, data } from "../../api/client";
import { accountKey, useAccountParam, useAction, useQuests } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Pending, Progress } from "../../ui/bits";
import { Modal } from "../../ui/Modal";
import { useAssistant } from "../chat/enabled";
import { Editor } from "./Editor";
import { noteKey, useLibrary, useNote, type Note, type Summary, type Plan } from "./hooks";
import { Body, Steps } from "./Steps";

export default function Notes() {
  const { noteId, openNote } = useWorkspace();
  const note = useNote(noteId);
  if (!noteId) return <Library />;
  return (
    <div className="notes">
      <div>
        <button className="quiet" onClick={() => openNote(null)}>
          ← All notes
        </button>
      </div>
      {note.data && !note.error ? (
        <Detail key={noteId} note={note.data} />
      ) : (
        <Pending error={note.error} onRetry={() => void note.refetch()} />
      )}
    </div>
  );
}

function Counts({ note }: { note: Summary }) {
  if (!note.total_count) return null;
  return (
    <span className="note-row note-progress">
      <Progress value={note.done_count} max={note.total_count} label="Plan progress" />
      <small>
        {note.done_count} / {note.total_count} done
        {note.unknown_count ? " · " + note.unknown_count + " unknown" : ""}
      </small>
    </span>
  );
}

function Library() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<"new" | "plan" | null>(null);
  const library = useLibrary(q);
  const { openNote } = useWorkspace();
  function group(rows: Summary[]) {
    return rows.map((n) => (
      <button key={n.id} className="note-card" onClick={() => openNote(n.id)}>
        <span className="note-row">
          <strong className="note-flex">{n.title}</strong>
          <small>
            {n.backlink_count ? n.backlink_count + " mentions · " : ""}
            {new Date(n.updated_at).toLocaleDateString()}
          </small>
        </span>
        <Counts note={n} />
        {n.do_next && (
          <span>
            <small>Do next</small> {n.do_next.label}
          </span>
        )}
      </button>
    ));
  }
  const active = library.data?.filter((n) => !n.archived) ?? [];
  const pinned = active.filter((n) => n.pinned);
  const archive = library.data?.filter((n) => n.archived) ?? [];
  return (
    <section className="notes">
      <header className="note-row">
        <h1 className="note-flex">Notes</h1>
        <button onClick={() => setMode("plan")}>Plan from quest / milestone</button>
        <button className="primary-action" onClick={() => setMode("new")}>
          + New note
        </button>
      </header>
      <input
        type="search"
        aria-label="Search notes"
        placeholder="Search titles, notes and steps"
        maxLength={200}
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      {!library.data ? (
        <Pending error={library.error} onRetry={() => void library.refetch()} />
      ) : (
        <>
          {!!pinned.length && (
            <>
              <h2>Pinned</h2>
              {group(pinned)}
            </>
          )}
          {!!active.some((n) => !n.pinned) && (
            <>
              <h2>My notes</h2>
              {group(active.filter((n) => !n.pinned))}
            </>
          )}
          {!active.length && (
            <div className="panel note-empty">
              <h2>{q ? "No matching notes" : "What are you working towards?"}</h2>
              {!q && (
                <p>
                  Start a note for this character or build a plan from a quest. Add steps to track
                  your progress as you play.
                </p>
              )}
            </div>
          )}
          <details>
            <summary>Archived ({archive.length})</summary>
            {group(archive)}
          </details>
        </>
      )}
      {mode && <NewNote plan={mode === "plan"} close={() => setMode(null)} />}
    </section>
  );
}

function NewNote({ plan, close }: { plan: boolean; close: () => void }) {
  const query = useAccountParam();
  const client = useQueryClient();
  const { openNote } = useWorkspace();
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<Plan["kind"]>("quest");
  const quests = useQuests(plan && kind === "quest");
  const milestones = useQuery({
    queryKey: accountKey(query.account_id, "milestones"),
    enabled: plan && kind === "milestone",
    queryFn: () => data(api.GET("/api/notes/milestones", { params: { query } })),
  });
  const submitting = useRef(false);
  const create = useAction(
    () => {
      if (!plan)
        return data(
          api.POST("/api/notes", {
            params: { query },
            body: { title: title.trim(), pinned: false, body_md: "" },
          }),
        );
      const body: Plan =
        kind === "quest" ? { kind, target_key: title } : milestones.data![Number(title)]!;
      return data(api.POST("/api/notes/generate", { params: { query }, body }));
    },
    {
      onSuccess: (n) => {
        client.setQueryData(noteKey(query.account_id, n.id), n);
        openNote(n.id);
      },
    },
  );
  return (
    <Modal title={plan ? "Start a goal plan" : "New note"} onClose={close}>
      <form
        className="notes"
        onSubmit={(e) => {
          e.preventDefault();
          if (submitting.current || create.isPending) return;
          submitting.current = true;
          create.mutate(undefined, {
            onSettled: () => {
              submitting.current = false;
            },
          });
        }}
      >
        {plan ? (
          <>
            <select
              aria-label="Plan from"
              value={kind}
              onChange={(e) => {
                setTitle("");
                setKind(e.target.value as Plan["kind"]);
              }}
            >
              <option value="quest">Quest</option>
              <option value="milestone">Skilling milestone</option>
            </select>
            <select
              aria-label="Plan target"
              required
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            >
              <option value="">Choose a {kind}</option>
              {kind === "quest"
                ? quests.data?.map((q) => (
                    <option key={q.page} value={q.page}>
                      {q.name}
                    </option>
                  ))
                : milestones.data?.map((m, i) => (
                    <option key={i} value={i}>
                      {m.skill} · {m.target_key}
                    </option>
                  ))}
            </select>
            {kind === "quest" && !quests.isLoading && !quests.data?.length && (
              <p>Sync Wiki Data or sync your character to load quests.</p>
            )}
            <small>Uses saved requirements. Sync Wiki Data for the latest prerequisites.</small>
          </>
        ) : (
          <input
            autoFocus
            required
            maxLength={200}
            aria-label="Note title"
            placeholder="Note title"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        )}
        <button className="primary-action" disabled={!title.trim() || create.isPending}>
          {plan ? "Create plan" : "Create note"}
        </button>
      </form>
    </Modal>
  );
}

function Detail({ note }: { note: Note }) {
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [assistant] = useAssistant();
  const work = useWorkspace();
  const query = useAccountParam();
  const params = { query, path: { note_id: note.id } };
  const expected_version = note.version;
  const change = useAction((changes: { pinned?: boolean; archived?: boolean }) =>
    data(api.PATCH("/api/notes/{note_id}", { params, body: { ...changes, expected_version } })),
  );
  const remove = useAction(
    () =>
      data(
        api.DELETE("/api/notes/{note_id}", {
          params: { ...params, query: { ...query, expected_version } },
        }),
      ),
    { onSuccess: () => work.openNote(null) },
  );
  if (editing) return <Editor note={note} close={() => setEditing(false)} />;
  return (
    <>
      <header className="note-row">
        <h1 className="note-flex">{note.title}</h1>
        <button className="primary-action" onClick={() => setEditing(true)}>
          Edit
        </button>
        <button disabled={change.isPending} onClick={() => change.mutate({ pinned: !note.pinned })}>
          {note.pinned ? "Unpin" : "Pin"}
        </button>
        <button
          disabled={change.isPending}
          onClick={() => change.mutate({ archived: !note.archived })}
        >
          {note.archived ? "Restore" : "Archive"}
        </button>
        <button className="quiet" onClick={() => setDeleting(true)}>
          Delete
        </button>
        {assistant && (
          <button
            onClick={() => {
              work.setPendingQuestion("What should I do next in this plan?");
              work.setAsidePanel("ask");
              work.setWikiShown(false);
              work.setAsideOpen(true);
            }}
          >
            Ask AI about plan
          </button>
        )}
      </header>
      <Counts note={note} />
      <Steps note={note} />
      {note.body_md ? (
        <Body note={note} />
      ) : (
        <button className="quiet" onClick={() => setEditing(true)}>
          Write Markdown or type [[ to link something
        </button>
      )}
      {!!note.backlinks.length && (
        <footer className="note-row">
          <h2>Mentioned in</h2>
          {note.backlinks.map((n) => (
            <button key={n.id} onClick={() => work.openNote(n.id)}>
              {n.title}
            </button>
          ))}
        </footer>
      )}
      {deleting && (
        <Modal title="Permanently delete note?" onClose={() => setDeleting(false)}>
          <p>{note.title} and its steps will be deleted.</p>
          <button disabled={remove.isPending} onClick={() => remove.mutate()}>
            Delete permanently
          </button>
        </Modal>
      )}
    </>
  );
}
