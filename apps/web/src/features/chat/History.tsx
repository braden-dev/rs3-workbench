import type { UseQueryResult } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, data, type ChatThread } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { Empty, Pending } from "../../ui/bits";
import { formatAgo, useNow } from "../../ui/format";
import { Icon } from "../../ui/icons";

/** Earlier conversations of this character, the latest first. */
export function History({ threads, openId, onOpen, onDeleted, onClose }: {
  threads: UseQueryResult<ChatThread[]>;
  /** The one on screen. */
  openId: string | undefined;
  onOpen: (threadId: string) => void;
  onDeleted: (threadId: string) => void;
  onClose: () => void;
}) {
  const query = useAccountParam();
  const now = useNow(60_000);
  const panel = useRef<HTMLDivElement>(null);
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
      {!threads.data && (
        <Pending error={threads.error} onRetry={() => void threads.refetch()} />
      )}
      {threads.data?.length === 0 && <Empty>No earlier chats with this character.</Empty>}
      <ul>
        {threads.data?.map((thread) => (
          <li key={thread.id}>
            <button
              type="button"
              className="quiet"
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
                className="icon-button quiet"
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
    </div>
  );
}
