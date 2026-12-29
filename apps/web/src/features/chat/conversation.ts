import type {
  ActionProposal,
  AskResult,
  ChatStreamEvent,
  ChatThread,
  EvidenceCard,
  ExecutionResult,
  ThreadDetail,
  ThreadMessage,
} from "../../api/client";

/** Something the AI looked up on the way to its answer. */
export interface ToolStep {
  id: string;
  name: string;
  label: string;
  state: "running" | "done" | "failed";
}

export interface Message {
  /** Its name on this page, which it keeps when the server gives it one of its own. */
  id: string;
  role: "user" | "assistant";
  text: string;
  steps: ToolStep[];
  cards: EvidenceCard[];
  proposals: ActionProposal[];
  /** The cards that the text rests on. Null until the whole of it has been checked. */
  cited: string[] | null;
  error: string | null;
  isStreaming: boolean;
  /** Whether the server has the question. If not, asking it again takes its place. */
  isKept: boolean;
}

export interface Conversation {
  /** Null until the first question has been stored, and always with a server that keeps none. */
  thread: ChatThread | null;
  messages: Message[];
  /** What became of suggestions in an earlier visit. */
  outcomes: ExecutionResult[];
  /** Taken up again where it was left, and not begun just now. */
  isReopened: boolean;
}

export const NEW_CONVERSATION: Conversation = {
  thread: null,
  messages: [],
  outcomes: [],
  isReopened: false,
};

const EMPTY = {
  steps: [],
  cards: [],
  proposals: [],
  cited: null,
  error: null,
  isStreaming: false,
  isKept: false,
} satisfies Partial<Message>;

/** Its place is kept from the start, so that later questions can't take it. */
export const STILL_WRITING = "This answer isn’t finished yet";

const stored = (message: ThreadMessage): Message => ({
  id: message.id,
  role: message.role,
  text: message.content,
  steps: message.tool_events.map(({ id, name, label, is_error }) => ({
    id,
    name,
    label,
    state: is_error ? "failed" : "done",
  })),
  cards: message.cards,
  proposals: message.proposals,
  cited: message.cited,
  error: message.is_pending ? STILL_WRITING : message.error,
  isStreaming: false,
  isKept: true,
});

export const opened = ({ thread, messages, outcomes }: ThreadDetail): Conversation => ({
  thread,
  messages: messages.map(stored),
  outcomes,
  isReopened: true,
});

/** With a question, and the place where `id` will be answered. */
export const asked = (all: Conversation, id: string, question: string): Conversation => ({
  ...all,
  messages: [
    ...all.messages,
    { ...EMPTY, id: `${id}:question`, role: "user", text: question },
    { ...EMPTY, id, role: "assistant", text: "", isStreaming: true },
  ],
});

/** Without a last question that the server never got, for it to be asked again. */
export const withoutLost = (all: Conversation): Conversation =>
  all.messages.at(-1)?.isKept ? all : { ...all, messages: all.messages.slice(0, -2) };

const change = (
  all: Conversation,
  id: string,
  changes: Partial<Message> | ((message: Message) => Partial<Message>),
): Conversation => ({
  ...all,
  messages: all.messages.map((message) =>
    message.id === id
      ? { ...message, ...(typeof changes === "function" ? changes(message) : changes) }
      : message,
  ),
});

/** Whatever was shown of an answer gives way to what the server has kept of it. */
export const settled = (all: Conversation, id: string, message: ThreadMessage): Conversation =>
  change(all, id, { ...stored(message), id });

export const failed = (all: Conversation, id: string, error: string): Conversation =>
  change(all, id, ({ steps }) => ({
    error,
    isStreaming: false,
    // Nobody will say what became of these.
    steps: steps.filter(({ state }) => state !== "running"),
  }));

/** From a server that answers one question at a time, all at once. */
export const answered = (all: Conversation, id: string, result: AskResult): Conversation =>
  change(all, id, {
    text: result.text,
    cards: result.evidence,
    proposals: result.proposals,
    cited: result.cited,
    error: result.error,
    isStreaming: false,
  });

/** What one event changes about the answer `id`. Those of a later server are passed over. */
export function receive(all: Conversation, id: string, event: ChatStreamEvent): Conversation {
  switch (event.type) {
    case "thread":
      return { ...change(all, id, { isKept: true }), thread: event.thread };
    case "tool_start":
      return change(all, id, ({ steps }) => ({
        steps: [
          ...steps,
          { id: event.id, name: event.name, label: event.label, state: "running" },
        ],
      }));
    case "tool_done":
      return change(all, id, ({ steps }) => ({
        steps: steps.map((step) =>
          step.id === event.id
            ? { ...step, label: event.label, state: event.is_error ? "failed" : "done" }
            : step,
        ),
      }));
    case "card":
      return change(all, id, ({ cards }) => ({ cards: [...cards, event.card] }));
    case "proposal":
      return change(all, id, ({ proposals }) => ({ proposals: [...proposals, event.proposal] }));
    case "text_delta":
      return change(all, id, ({ text }) => ({ text: text + event.text }));
    case "replace_text":
      return change(all, id, { text: event.text });
    case "error":
      return change(all, id, { error: event.message });
    case "done":
      return settled(all, id, event.message);
    default:
      return all;
  }
}

/** `[E1]` or `[E1, E2]`, in a group so that `split` keeps them. */
export const CITATION = /(\[\s*E\d+(?:\s*,\s*E\d+)*\s*\])/;

export const idsIn = (citation: string): string[] => citation.match(/E\d+/g) ?? [];

/** For the clipboard, where nobody could look them up. */
export const withoutCitations = (text: string): string =>
  text.replace(new RegExp(`\\s*${CITATION.source}`, "g"), "");

/**
 * The cards to draw in full, and the others. A place that was looked up always is. So is a wiki
 * page, once however many of its sections were read, unless the answer rests on other pages: a
 * search goes past some that turn out not to matter.
 * Items lead if the answer rests on them, or if it was about finding one and doesn't say what it
 * rests on. The others were only there to begin with. Without an answer, all of them have to do.
 */
export function arrange({ cards, cited, text, steps }: Message): [EvidenceCard[], EvidenceCard[]] {
  // Until it has been checked, whatever it refers to so far.
  const known = new Set(cited ?? text.split(CITATION).flatMap((part, i) => (i % 2 ? idsIn(part) : [])));
  const wasAboutItems =
    cited?.length === 0 && steps.some(({ name }) => name === "get_item_sources");
  const pages = cards.filter(({ ui_data }) => ui_data?.kind === "wiki");
  const citedPages = pages.filter(({ id }) => known.has(id ?? ""));
  const shownPages = (citedPages.length > 0 ? citedPages : pages).filter(
    (card, at, all) => all.findIndex(({ subject }) => subject === card.subject) === at,
  );
  const leads = (card: EvidenceCard) => {
    const kind = card.ui_data?.kind;
    if (kind === "place") return true;
    if (kind === "wiki") return shownPages.includes(card);
    if (!text && cited !== null) return true;
    return kind === "item" && (wasAboutItems || known.has(card.id ?? ""));
  };
  return [cards.filter(leads), cards.filter((card) => !leads(card))];
}
