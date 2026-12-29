import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, data, type AskResult, type ChatRequest, type ThreadDetail } from "../../api/client";
import { accountKey, useAccountParam } from "../../api/hooks";
import { useIsCurrent, useWorkbenchMutation } from "../../state/identity";
import { useNotify } from "../../state/toasts";
import {
  answered,
  asked,
  failed,
  NEW_CONVERSATION,
  opened,
  receive,
  settled,
  withoutLost,
  type Conversation,
} from "./conversation";
import { CUT_OFF, streamAnswer } from "./stream";

/** An answer that is being waited for. */
interface Turn {
  /** The message that it goes into. */
  id: string;
  question: string;
  controller: AbortController;
  /** Where the server keeps it, once that has said so. */
  threadId: string | null;
  answerId: string | null;
}

/** What a question is about, besides what it says. */
export type Context = Pick<ChatRequest, "run_id" | "quest_page" | "note_id" | "lookup_subject">;

export const STOPPED = "Stopped before it was finished";
/** The server still checks what there was of an answer after it was stopped. */
const LOOKS_AFTER_MS = [300, 900, 2500];

let turns = 0;
const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export const useThreads = () => {
  const { account_id } = useAccountParam();
  return useQuery({
    queryKey: accountKey(account_id, "chat-threads"),
    queryFn: () => data(api.GET("/api/chat/threads", { params: { query: { account_id } } })),
  });
};

/**
 * The conversation on screen, for one character. It ends with the component: another character,
 * person or server gets one of its own, and an answer that was still on its way is called off.
 */
export function useChat() {
  const client = useQueryClient();
  const notify = useNotify();
  const isCurrent = useIsCurrent();
  const { account_id } = useAccountParam();
  const [conversation, setConversation] = useState<Conversation>(NEW_CONVERSATION);
  const [isRunning, setRunning] = useState(false);
  const [isOpening, setOpening] = useState(false);
  /** The server is from before 0.4: it answers one question at a time, and keeps none of them. */
  const [isOld, setOld] = useState(false);
  const running = useRef<Turn | null>(null);
  /** Goes up whenever another conversation is asked for, which makes late ones worthless. */
  const visit = useRef(0);

  const callOff = useCallback(() => {
    running.current?.controller.abort();
    running.current = null;
  }, []);
  useEffect(
    () => () => {
      visit.current++;
      callOff();
    },
    [callOff],
  );

  const threadsKey = accountKey(account_id, "chat-threads");
  const readThread = async (thread_id: string) => {
    const params = { path: { thread_id }, query: { account_id } };
    const detail = await client.fetchQuery({
      queryKey: accountKey(account_id, "chat-thread", thread_id),
      queryFn: () => data(api.GET("/api/chat/threads/{thread_id}", { params })),
      staleTime: 0,
    });
    return detail as ThreadDetail; // `openapi-fetch` forgets that a point is two numbers
  };

  /** What was on screen when an answer was cut short hadn't been checked yet. */
  const lookAfter = async ({ id, threadId, answerId }: Pick<Turn, "id" | "threadId" | "answerId">) => {
    if (!threadId || !answerId) return;
    const seen = visit.current;
    for (const wait of LOOKS_AFTER_MS) {
      await pause(wait);
      if (visit.current !== seen || !isCurrent()) return;
      const detail = await readThread(threadId).catch(() => null);
      if (visit.current !== seen) return;
      const answer = detail?.messages.find((message) => message.id === answerId);
      if (answer && !answer.is_pending) return setConversation((all) => settled(all, id, answer));
    }
  };

  const ask = useWorkbenchMutation({
    networkMode: "always", // it would wait, without a word, for the connection to come back
    mutationFn: async ({ turn, body }: { turn: Turn; body: ChatRequest }) => {
      const { signal } = turn.controller;
      const isWanted = () => !signal.aborted && isCurrent();
      const update = (next: (all: Conversation) => Conversation) => {
        if (isWanted()) setConversation(next);
      };
      try {
        if (!isOld) {
          try {
            for await (const event of streamAnswer(account_id, body, signal)) {
              if (event.type === "thread") {
                turn.threadId = event.thread.id;
                turn.answerId = event.answer_id;
              }
              update((all) => receive(all, turn.id, event));
            }
            return;
          } catch (error) {
            const isUnknown = error instanceof ApiError && error.isUnknownRequest;
            // Whoever has taken over since must not have this sent again in their name.
            if (!isUnknown || !isWanted()) throw error;
            setOld(true);
          }
        }
        const result = await data(
          api.POST("/api/ask", {
            params: { query: { account_id } },
            body: { question: body.message, run_id: body.run_id, quest_page: body.quest_page },
            signal,
          }),
        );
        update((all) => answered(all, turn.id, result as AskResult));
      } catch (error) {
        if (signal.aborted) return; // which is no news to whoever did that
        update((all) => {
          const next = failed(all, turn.id, (error as Error).message);
          // It was deleted elsewhere. Asked again, it starts another.
          const isGone = error instanceof ApiError && error.code === "not_found";
          return isGone ? { ...next, thread: null } : next;
        });
        if (error instanceof ApiError && error.code === CUT_OFF) void lookAfter(turn);
        throw error; // for `IdentityProvider`, if this person was refused
      }
    },
    onSettled: (_result, _error, { turn }) => {
      if (running.current === turn) {
        running.current = null;
        setRunning(false);
      }
      void client.invalidateQueries({ queryKey: threadsKey });
    },
  });

  const begin = (question: string, context: Context, from: Conversation) => {
    const turn: Turn = {
      id: `turn-${++turns}`,
      question,
      controller: new AbortController(),
      threadId: from.thread?.id ?? null,
      answerId: null,
    };
    running.current = turn;
    setRunning(true);
    setConversation(asked(from, turn.id, question));
    ask.mutate({ turn, body: { message: question, thread_id: turn.threadId, ...context } });
  };

  /** Leaves what is on screen for something else. */
  const leave = () => {
    callOff();
    setRunning(false);
    return ++visit.current;
  };

  return {
    ...conversation,
    isRunning,
    isOpening,
    isOld,

    send: (question: string, context: Context) => {
      if (!running.current && !isOpening) begin(question, context, conversation);
    },

    /** The last question once more. */
    retry: (context: Context) => {
      const question = conversation.messages.at(-2)?.text;
      if (question && !running.current) begin(question, context, withoutLost(conversation));
    },

    stop: () => {
      const turn = running.current;
      if (!turn) return;
      callOff();
      setRunning(false);
      setConversation((all) => failed(all, turn.id, STOPPED));
      void lookAfter(turn);
    },

    startNew: () => {
      leave();
      setOpening(false);
      setConversation(NEW_CONVERSATION);
    },

    open: async (threadId: string) => {
      const seen = leave();
      setOpening(true);
      try {
        const detail = await readThread(threadId);
        if (visit.current !== seen || !isCurrent()) return;
        setConversation(opened(detail));
        // Left just now, they are about to be there. In another tab they can take longer.
        for (const { id, is_pending } of detail.messages) {
          if (is_pending) void lookAfter({ id, threadId, answerId: id });
        }
      } catch (error) {
        if (visit.current === seen) notify(error as Error);
      } finally {
        if (visit.current === seen) setOpening(false);
      }
    },
  };
}

export type Chat = ReturnType<typeof useChat>;
