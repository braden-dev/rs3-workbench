import type { UseQueryResult } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, data, type ChatThread } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { Empty, Pending } from "../../ui/bits";
import { formatAgo, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";

const PAGE_SIZE = 30;
const DAY_MS = 86_400_000;

function dateBucket(iso: string, now: number): string {
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return "Older";
  const today = new Date(now);
  const startToday = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  if (ts >= startToday) return "Today";
  if (ts >= startToday - DAY_MS) return "Yesterday";
  if (ts >= startToday - 7 * DAY_MS) return "Last 7 days";
  if (ts >= startToday - 30 * DAY_MS) return "Last 30 days";
  return "Older";
}

/** Earlier conversations of this character, searchable and grouped by date. */
export function History({ threads, openId, onOpen, onDeleted, onNew, onClose }: {
  threads: UseQueryResult<ChatThread[]>;
  /** The one on screen. */
  openId: string | undefined;
  onOpen: (threadId: string) => void;
  onDeleted: (threadId: string) => void;
  onNew: () => void;
  onClose: () => void;
}) {
  const query = useAccountParam();
  const now = useNow(60_000);
  const panel = useRef<HTMLDivElement>(null);
  const [filter, setFilter] = useState("");
  const [shown, setShown] = useState(PAGE_SIZE);
  /** The one whose button for that was pressed once. It takes a second time. */
  const [doomed, setDoomed] = useState<string | null>(null);
  useEffect(() => {
    panel.current?.focus();
  }, []);
  const remove = useAction(
    (thread_id: string) =>
      data(
        api.DELETE("/api/chat/threads/{thread_id}", { params: { query, path: { thread_id } } }),
      ),
    {
      onSuccess: (_, threadId) => {
        panel.current?.focus(); // the button that had it goes away
        onDeleted(threadId);
      },
    },
  );
  const all = threads.data ?? [];
  const needle = filter.trim().toLowerCase();
  const matched = useMemo(
    () => (needle ? all.filter((thread) => thread.title.toLowerCase().includes(needle)) : all),
    [all, needle],
  );
  const visible = matched.slice(0, shown);
  const remaining = matched.length - visible.length;
  const groups = useMemo(() => {
    const out: { label: string; items: ChatThread[] }[] = [];
    for (const thread of visible) {
      const label = dateBucket(thread.updated_at, now);
      const last = out.at(-1);
      if (last && last.label === label) last.items.push(thread);
      else out.push({ label, items: [thread] });
    }
    return out;
  }, [visible, now]);

  return (
    <div
      ref={panel}
      tabIndex={-1}
      className="chat-history"
      role="group"
      aria-label="Earlier chats"
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation(); // or the side panel would close as well
        onClose();
      }}
    >
      <header className="chat-history-head">
        <strong>Earlier chats{all.length > 0 ? ` (${all.length})` : ""}</strong>
        <div className="chat-history-actions">
          <button
            type="button"
            className="quiet"
            onClick={onNew}
          >
            <Icon name="plus" /> New
          </button>
          <button
            type="button"
            className="icon-button quiet"
            aria-label="Close earlier chats"
            title="Close"
            onClick={onClose}
          >
            <Icon name="x" />
          </button>
        </div>
      </header>
      {all.length > 0 && (
        <div className="chat-history-search">
          <input
            type="search"
            aria-label="Search earlier chats"
            placeholder="Search chats…"
            value={filter}
            onChange={(event) => {
              setFilter(event.target.value);
              setShown(PAGE_SIZE);
            }}
          />
        </div>
      )}
      <div className="chat-history-list">
        {!threads.data && (
          <Pending error={threads.error} onRetry={() => void threads.refetch()} />
        )}
        {threads.data?.length === 0 && <Empty>No earlier chats with this character.</Empty>}
        {all.length > 0 && matched.length === 0 && (
          <Empty>No chats match “{filter.trim()}”.</Empty>
        )}
        {groups.map((group) => (
          <section key={group.label} className="chat-history-group">
            <h3>{group.label}</h3>
            <ul>
              {group.items.map((thread) => (
                <li key={thread.id}>
                  <button
                    type="button"
                    className="quiet"
                    title={thread.title}
                    aria-current={thread.id === openId || undefined}
                    onClick={() => onOpen(thread.id)}
                  >
                    <span>{thread.title}</span>
                    <small>{formatAgo(thread.updated_at, now)}</small>
                  </button>
                  {doomed === thread.id ? (
                    <button
                      type="button"
                      className="chat-delete"
                      disabled={remove.isPending}
                      aria-label={`Really delete “${thread.title}”`}
                      onClick={() => remove.mutate(thread.id)}
                      onBlur={() => setDoomed(null)}
                    >
                      Delete?
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="icon-button quiet chat-trash"
                      aria-label={`Delete “${thread.title}”`}
                      title="Delete"
                      onClick={() => setDoomed(thread.id)}
                    >
                      <Icon name="trash" />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </section>
        ))}
        {remaining > 0 && (
          <button
            type="button"
            className="quiet chat-history-more"
            onClick={() => setShown((count) => count + PAGE_SIZE)}
          >
            Show more ({remaining} older)
          </button>
        )}
      </div>
    </div>
  );
}
