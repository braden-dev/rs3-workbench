import { useNote } from "../notes/hooks";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useAuiState,
  useExternalStoreRuntime,
  type AppendMessage,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, data } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { Icon } from "../../ui/icons";
import { useDisplayedRun } from "../run/displayedRun";
import { Answer } from "./Answer";
import { withoutCitations, type Message } from "./conversation";
import { History } from "./History";
import { ContextStrip, nameOf, Starters } from "./Starters";
import { useChat, useThreads, type Context } from "./useChat";
import "./chat.css";

/** As much as the server takes. */
const MAX_LENGTH = 2000;

/** What assistant-ui needs to know of one, which includes what is copied. The rest is ours. */
const convertMessage = (message: Message): ThreadMessageLike => ({
  id: message.id,
  role: message.role,
  content: [{ type: "text", text: withoutCitations(message.text) }],
  ...(message.role === "assistant" && {
    status: message.isStreaming ? { type: "running" } : { type: "complete", reason: "stop" },
  }),
  metadata: { custom: { message } },
});

const textOf = ({ content }: AppendMessage) =>
  content.map((part) => (part.type === "text" ? part.text : "")).join("").trim();

/**
 * A conversation with the AI about what is on screen.
 *
 * assistant-ui does what is easy to get wrong about one: the text field that grows and knows when
 * Enter means it, a question that stays at the top while its answer grows below it, and copying.
 * What is said is kept by `useChat`, and drawn by `Answer`.
 */
export default function Chat() {
  const {
    tab, noteId, subject, isNarrow, isChatExpanded, setChatExpanded, pendingQuestion, setPendingQuestion,
  } = useWorkspace();
  const { id: runId, view: run, previewPage, isKnown } = useDisplayedRun();
  const note = useNote(tab === "notes" ? noteId : null).data;
  const chat = useChat();
  const threads = useThreads();
  const [isHistoryOpen, setHistoryOpen] = useState(false);
  const historyToggle = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const { messages, isRunning } = chat;
  // Gone with the chat, which can be turned off while it takes all of the room.
  useEffect(() => () => setChatExpanded(false), [setChatExpanded]);

  const context: Context = {
    note_id: tab === "notes" ? noteId ?? undefined : undefined,
    run_id: runId,
    quest_page: previewPage ?? undefined,
    lookup_subject: subject && {
      kind: subject.kind === "item" ? "item" : "place",
      name: nameOf(subject).slice(0, 200),
    },
  };
  const ask = (question: string) => {
    setHistoryOpen(false);
    chat.send(question, context);
  };
  const runtime = useExternalStoreRuntime({
    messages,
    convertMessage,
    isRunning,
    isSendDisabled: !isKnown || chat.isOpening,
    onNew: async (message) => ask(textOf(message)),
    onCancel: async () => chat.stop(),
  });
  const lastSuggestion = useRef("");
  useEffect(() => {
    if (!pendingQuestion) return;
    setHistoryOpen(false);
    // Never discard an unfinished question. Only replace a previous untouched suggestion.
    const composer = runtime.thread.composer;
    const draft = composer.getState().text;
    const keep = draft && draft !== lastSuggestion.current;
    const next = keep ? `${draft}\n${pendingQuestion}` : pendingQuestion;
    if (!draft.endsWith(pendingQuestion) && next.length <= MAX_LENGTH) composer.setText(next);
    lastSuggestion.current = pendingQuestion;
    setPendingQuestion(null);
    // The mobile drawer first takes focus itself when it opens.
    requestAnimationFrame(() => input.current?.focus());
  }, [pendingQuestion, runtime, setPendingQuestion]);

  const closeHistory = () => {
    setHistoryOpen(false);
    historyToggle.current?.focus();
  };
  const startNew = () => {
    chat.startNew();
    setHistoryOpen(false);
    requestAnimationFrame(() => input.current?.focus());
  };
  const isOld =
    chat.isOld || (threads.error instanceof ApiError && threads.error.isUnknownRequest);
  const last = messages.at(-1);

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root
        className="panel ask"
        data-active={messages.length > 0 || isHistoryOpen || chat.isOpening || undefined}
      >
        <header className="panel-head">
          <h2>Ask AI</h2>
          <AiStatus />
          <div className="chat-tools">
            {messages.length > 0 && (
              <button
                type="button"
                className="icon-button quiet"
                aria-label="New chat"
                title="New chat"
                onClick={startNew}
              >
                <Icon name="plus" />
              </button>
            )}
            {!isOld && (
              <button
                ref={historyToggle}
                type="button"
                className="icon-button quiet"
                aria-label="Earlier chats"
                title="Earlier chats"
                aria-expanded={isHistoryOpen}
                onClick={() => setHistoryOpen(!isHistoryOpen)}
              >
                <Icon name="history" />
              </button>
            )}
            <button
              type="button"
              className="icon-button quiet"
              aria-label={isChatExpanded ? "Make the chat smaller" : "Expand the chat"}
              title={isChatExpanded ? "Smaller" : "Expand"}
              aria-pressed={isChatExpanded}
              onClick={() => setChatExpanded(!isChatExpanded)}
            >
              <Icon name={isChatExpanded ? "shrink" : "expand"} />
            </button>
          </div>
        </header>
        <div className="chat-body" data-history={isHistoryOpen || undefined}>
          {isHistoryOpen && (
            <History
              threads={threads}
              openId={chat.thread?.id}
              onOpen={(threadId) => {
                if (!isChatExpanded) setHistoryOpen(false);
                void chat.open(threadId);
                requestAnimationFrame(() => input.current?.focus());
              }}
              onDeleted={(threadId) => {
                if (threadId === chat.thread?.id) chat.startNew();
              }}
              onNew={startNew}
              onClose={closeHistory}
            />
          )}
          <div className="chat-main" inert={isHistoryOpen && !isChatExpanded}>
            {chat.isOpening && <p className="empty">Loading…</p>}
            {messages.length > 0 && !chat.isOpening && (
              <ThreadPrimitive.Viewport
                className="chat-messages"
                turnAnchor="top" // so that an answer is read from its beginning
                scrollToBottomOnInitialize={chat.isReopened}
                role="log"
                aria-label="Conversation"
                aria-busy={isRunning}
                tabIndex={0}
              >
                <ThreadPrimitive.Messages>
                  {({ message }) => {
                    const said = message.metadata.custom.message as Message | undefined;
                    if (!said) return null;
                    return (
                      <MessagePrimitive.Root className={`chat-message chat-message-${said.role}`}>
                        {said.role === "user" ? (
                          <p>{said.text}</p>
                        ) : (
                          <Answer
                            message={said}
                            outcomes={chat.outcomes}
                            onRetry={
                              said === last && !isRunning ? () => chat.retry(context) : undefined
                            }
                          />
                        )}
                      </MessagePrimitive.Root>
                    );
                  }}
                </ThreadPrimitive.Messages>
                <ThreadPrimitive.ScrollToBottom
                  className="icon-button chat-to-end"
                  aria-label="To the end"
                >
                  <Icon name="chevron" />
                </ThreadPrimitive.ScrollToBottom>
              </ThreadPrimitive.Viewport>
            )}
            {messages.length === 0 && !chat.isOpening && (
              <Starters
                run={run}
                subject={subject}
                onAsk={(question) => {
                  if (!isKnown) return;
                  ask(question);
                  input.current?.focus({ preventScroll: true }); // the button goes away
                }}
              />
            )}
            <ComposerPrimitive.Root className="ask-form">
              <ComposerPrimitive.Input
                ref={input}
                aria-label="Question"
                maxLength={MAX_LENGTH}
                minRows={1}
                maxRows={isNarrow ? 5 : 8}
                addAttachmentOnPaste={false}
                placeholder={`Ask AI about ${note?.title ?? run?.title ?? "any quest"}, your stats, or what to do next…`}
              />
              <Submit
                isRunning={isRunning}
                onStop={() => {
                  chat.stop();
                  input.current?.focus({ preventScroll: true });
                }}
              />
            </ComposerPrimitive.Root>
            {note ? <small className="note-context">Open note · {note.title}</small> : <ContextStrip run={run} subject={subject} />}
            {isOld && (
              <p className="muted">
                This server is older than the app: it takes each question on its own, and keeps none.
              </p>
            )}
          </div>
        </div>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}

/** Sends, and while an answer is on its way stops that. */
function Submit({ isRunning, onStop }: { isRunning: boolean; onStop: () => void }) {
  const canSend = useAuiState(({ composer }) => composer.canSend);
  return isRunning ? (
    <button
      key="stop"
      type="button"
      className="icon-button"
      aria-label="Stop"
      title="Stop"
      onClick={onStop}
    >
      <Icon name="stop" />
    </button>
  ) : (
    <button
      key="ask"
      type="submit"
      className="icon-button primary-action"
      aria-label="Ask"
      title="Ask (Enter)"
      disabled={!canSend}
    >
      <Icon name="send" />
    </button>
  );
}

function AiStatus() {
  const { data: status } = useQuery({
    queryKey: ["llm-status"],
    queryFn: () => data(api.GET("/api/llm/status")),
    refetchInterval: 120_000,
  });
  if (!status) return null;
  return status.is_offline ? (
    <span
      className="ai-status"
      title={`Answered with facts from your saved data. ${status.health.detail}`}
    >
      <span className="dot" /> Saved facts only
    </span>
  ) : (
    <span className="ai-status ai-ready" title={status.profile.name}>
      <span className="dot" /> AI Ready
    </span>
  );
}
