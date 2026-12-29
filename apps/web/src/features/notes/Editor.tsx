import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { api, ApiError, data } from "../../api/client";
import { accountKey } from "../../api/hooks";
import { useIsCurrent } from "../../state/identity";
import { useNotify } from "../../state/toasts";
import { noteKey, useTargets, type Note, type Target } from "./hooks";

type Fields = Pick<Note, "title" | "body_md">;
type DraftState = Fields & { status: string; dirty: boolean; conflict: boolean };

// A navigation away and immediately back shares the same in-flight save. No draft
// survives the query client that belongs to this login and server.
const queues = new WeakMap<QueryClient, Map<string, SaveQueue>>();
const titleRequired = "Title is required to save";
class TextConflict extends Error {}

class SaveQueue {
  private timer?: ReturnType<typeof setTimeout>;
  private sending = false;
  private synced: Fields & { version: number };
  private note: Pick<Note, "id" | "account_id">;
  private listeners = new Set<() => void>();
  private state: DraftState;
  constructor(
    private client: QueryClient,
    note: Note,
    private current: () => boolean,
    private notify: (message: Error) => void,
  ) {
    this.note = { id: note.id, account_id: note.account_id };
    this.synced = note;
    this.state = {
      title: note.title,
      body_md: note.body_md,
      dirty: false,
      status: "Saved",
      conflict: false,
    };
  }
  snapshot = () => this.state;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  };
  private update(change: Partial<DraftState>) {
    this.state = { ...this.state, ...change };
    this.listeners.forEach((fn) => fn());
  }
  adopt(note: Note) {
    if (this.state.dirty || this.sending || note.version <= this.synced.version) return;
    this.synced = note;
    this.update({ title: note.title, body_md: note.body_md });
  }
  edit(change: Partial<Fields>) {
    this.update({
      ...change,
      dirty: true,
      status: this.state.conflict
        ? this.state.status
        : (change.title ?? this.state.title).trim()
          ? "Saving…"
          : titleRequired,
    });
    if (this.state.conflict) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(this.flush, 450);
  }
  leave() {
    if (!this.current()) return;
    if (!this.state.dirty) {
      queues.get(this.client)?.delete(this.note.id);
    } else if (!this.state.title.trim() || this.state.conflict) {
      clearTimeout(this.timer);
      this.notify(new Error(this.state.status + " · Reopen Edit to recover your draft."));
    } else {
      void this.flush();
    }
  }
  private async save(fields: Fields, retry = true): Promise<Note | undefined> {
    const { id: note_id, account_id } = this.note;
    const params = { query: { account_id }, path: { note_id } };
    try {
      return await data(
        api.PATCH("/api/notes/{note_id}", {
          params,
          body: { ...fields, expected_version: this.synced.version },
        }),
      );
    } catch (error) {
      if (!(error instanceof ApiError && error.isConflict)) throw error;
      if (!this.current()) return;
      const latest = await data(api.GET("/api/notes/{note_id}", { params }));
      if (!this.current()) return;
      if (latest.title !== this.synced.title || latest.body_md !== this.synced.body_md) {
        throw new TextConflict();
      }
      // A step, pin or other metadata changed. Keep newer keystrokes queued.
      this.synced = latest;
      if (!retry) throw new Error("The plan is still changing. Retry to save your edits.");
      return this.save(fields, false);
    }
  }
  flush = async () => {
    if (!this.current() || this.sending || !this.state.dirty || this.state.conflict) return;
    clearTimeout(this.timer);
    const { title, body_md } = this.state;
    if (!title.trim()) {
      this.update({ status: titleRequired });
      return;
    }
    const { id: note_id, account_id } = this.note;
    this.sending = true;
    this.update({ status: "Saving…" });
    try {
      const saved = await this.save({ title, body_md });
      if (!saved || !this.current()) return;
      this.synced = saved;
      const key = noteKey(account_id, note_id);
      void this.client.cancelQueries({ queryKey: key });
      this.client.setQueryData<Note>(key, (cached) =>
        cached && cached.version > saved.version ? cached : saved,
      );
      for (const name of ["notes", "note-targets", "note"]) {
        void this.client.invalidateQueries({
          queryKey: accountKey(account_id, name),
          refetchType: name === "notes" ? "active" : "none",
        });
      }
      if (title === this.state.title && body_md === this.state.body_md) {
        this.update({ status: "Saved", dirty: false });
        if (!this.listeners.size) queues.get(this.client)?.delete(note_id);
      }
    } catch (error) {
      if (!this.current()) return;
      const conflict = error instanceof TextConflict;
      const status = conflict
        ? "Conflict · Your edits are unsaved. Copy them before reloading."
        : "Not saved · " + String(error);
      this.update({ conflict, status });
      if (!this.listeners.size) this.notify(new Error(status));
      return;
    } finally {
      this.sending = false;
    }
    if (this.state.dirty) void this.flush();
  };
}

export function Editor({ note, close }: { note: Note; close: () => void }) {
  const client = useQueryClient();
  const current = useIsCurrent();
  const notify = useNotify();
  const [queue] = useState(() => {
    const map = queues.get(client) ?? new Map<string, SaveQueue>();
    queues.set(client, map);
    const saved = map.get(note.id);
    if (saved?.snapshot().dirty) return saved;
    const next = new SaveQueue(client, note, current, notify);
    map.set(note.id, next);
    return next;
  });
  const draft = useSyncExternalStore(queue.subscribe, queue.snapshot);
  useLayoutEffect(() => {
    queue.adopt(note);
  }, [note, queue, draft.dirty]);
  useEffect(() => {
    queues.get(client)?.set(note.id, queue);
    const leave = (e: BeforeUnloadEvent) => {
      if (queue.snapshot().dirty) {
        e.preventDefault();
        e.returnValue = true;
      }
    };
    window.addEventListener("beforeunload", leave);
    return () => {
      window.removeEventListener("beforeunload", leave);
      if (queues.get(client)?.get(note.id) === queue) queue.leave();
    };
  }, [queue, client, note.id]);
  const area = useRef<HTMLTextAreaElement>(null);
  const [picker, setPicker] = useState<{ start: number; query: string } | null>(null);
  const [index, setIndex] = useState(0);
  const [remote, setRemote] = useState(false);
  const input = picker?.query ?? "";
  const prefix = /^(quest|item|skill|note|place|wiki):/i.exec(input)?.[1]?.toLowerCase();
  const q = prefix ? input.slice(prefix.length + 1) : input;
  const local = useTargets(q, !!picker && !remote);
  const wiki = useQuery({
    queryKey: ["wiki-search", q],
    enabled: !!picker && remote && !!q,
    retry: false,
    queryFn: ({ signal }) =>
      data(api.GET("/api/wiki/search", { params: { query: { q } }, signal })),
  });
  const options: Target[] = remote
    ? (wiki.data ?? []).map((hit) => ({ kind: "wiki", target_key: hit.title, label: hit.title }))
    : (local.data ?? [])
        .filter((t) => !prefix || prefix === t.kind)
        .sort(
          (a, b) =>
            Number(b.label.toLowerCase().startsWith(q.toLowerCase())) -
            Number(a.label.toLowerCase().startsWith(q.toLowerCase())),
        )
        .slice(0, 10);
  function choose(target: Target) {
    if (!picker) return;
    const value =
      target.kind === "note"
        ? target.target_key + "|" + target.label.replace(/[\[\]|\n]/g, " ")
        : target.target_key;
    const inserted = "[[" + target.kind + ":" + value + "]]";
    const cursor = picker.start + inserted.length;
    queue.edit({
      body_md:
        draft.body_md.slice(0, picker.start) +
        inserted +
        draft.body_md.slice(picker.start + 2 + input.length).replace(/^\]\]/, ""),
    });
    setPicker(null);
    requestAnimationFrame(() => {
      area.current?.focus();
      area.current?.setSelectionRange(cursor, cursor);
    });
  }
  return (
    <div className="panel note-editor">
      <div className="note-row">
        <input
          aria-label="Note title"
          className="note-flex"
          value={draft.title}
          maxLength={200}
          onChange={(e) => queue.edit({ title: e.target.value })}
        />
        <small role="status">{draft.status}</small>
        {draft.conflict ? (
          <button
            onClick={() => {
              queues.get(client)?.delete(note.id);
              void client.invalidateQueries({ queryKey: noteKey(note.account_id, note.id) });
              close();
            }}
          >
            Discard edits &amp; reload
          </button>
        ) : (
          <button
            className="primary-action"
            disabled={!draft.title.trim() || (draft.dirty && draft.status === "Saving…")}
            onClick={() => (draft.dirty ? void queue.flush() : close())}
          >
            {draft.dirty && draft.title.trim() && draft.status !== "Saving…" ? "Retry" : "Done"}
          </button>
        )}
      </div>
      <textarea
        aria-label="Note body"
        ref={area}
        rows={12}
        placeholder="Write Markdown. Type [[ to link a quest, skill, item, place, Wiki page or note."
        value={draft.body_md}
        onClick={() => setPicker(null)}
        onChange={(e) => {
          const { value, selectionStart } = e.target;
          queue.edit({ body_md: value });
          const hit = /\[\[([^\[\]\n]{0,120})$/.exec(value.slice(0, selectionStart));
          setPicker(hit ? { start: hit.index, query: hit[1]! } : null);
          setRemote(false);
          setIndex(0);
        }}
        onKeyDown={(e) => {
          if (!picker) return;
          if (e.key === "Escape") {
            e.preventDefault();
            setPicker(null);
          }
          if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) setPicker(null);
          if (e.key === "Enter" && options[index]) {
            e.preventDefault();
            choose(options[index]!);
          }
          if (["ArrowDown", "ArrowUp"].includes(e.key) && options.length) {
            e.preventDefault();
            setIndex((index + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length);
          }
        }}
      />
      {picker && (
        <div className="note-picker" aria-label="Link picker">
          {options.map((t, i) => (
            <button
              key={t.kind + t.target_key}
              aria-pressed={i === index}
              onClick={() => choose(t)}
            >
              <small>{t.kind}</small>
              {t.label}
            </button>
          ))}
          {!remote && q && (
            <button
              className="link"
              onClick={() => {
                setIndex(0);
                setRemote(true);
              }}
            >
              Search RS3 Wiki for “{q}”
            </button>
          )}
          {remote && !options.length && (
            <small>{wiki.isFetching ? "Searching…" : "No Wiki results"}</small>
          )}
        </div>
      )}
      <small>Type [[ for links · ↑ ↓ to select · Enter to insert · Esc to close</small>
    </div>
  );
}
