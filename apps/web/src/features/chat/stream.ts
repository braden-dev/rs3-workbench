import { api, ApiError, type ChatRequest, type ChatStreamEvent } from "../../api/client";
import { EVENT_STREAM } from "../../desktop/bridge";

/**
 * Asks, and hands over what comes of it as it does. Ends after `done`, which has the answer as it
 * was stored, and throws if it is cut off before that.
 */
export async function* streamAnswer(
  account_id: string,
  body: ChatRequest,
  signal: AbortSignal,
): AsyncGenerator<ChatStreamEvent> {
  const { data: stream } = await api.POST("/api/chat/stream", {
    params: { query: { account_id } },
    body,
    parseAs: "stream",
    headers: { Accept: EVENT_STREAM },
    signal,
  });
  try {
    for await (const event of readEvents(stream as ReadableStream<Uint8Array>)) {
      yield event;
      if (event.type === "done") return;
    }
  } catch (error) {
    if (error instanceof ApiError || signal.aborted) throw error;
    throw cutOff();
  }
  throw cutOff();
}

/** The code of an answer whose beginning did arrive. */
export const CUT_OFF = "cut_off";
const cutOff = () =>
  new ApiError("The connection was lost before the answer was finished", 0, CUT_OFF);

/** Server-sent events, of which this server puts everything into the data. */
export async function* readEvents(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<ChatStreamEvent> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let unread = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return; // what is left by then was cut off
      unread += decoder.decode(value, { stream: true });
      const frames = unread.split(/\r?\n\r?\n/);
      unread = frames.pop()!;
      for (const frame of frames) {
        // Lines that begin with a colon only keep the connection open.
        const data = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart());
        if (data.length > 0) yield JSON.parse(data.join("\n")) as ChatStreamEvent;
      }
    }
  } finally {
    // Whoever stops reading halfway is done with the connection as well.
    void reader.cancel().catch(() => undefined);
  }
}
