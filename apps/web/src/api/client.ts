import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";
import { DesktopError, desktopFetch, isDesktop } from "../desktop/bridge";
import { accessToken } from "./token";

type Schemas = components["schemas"];

export type Account = Schemas["Account"];
export type AccountMode = Schemas["AccountMode"];
export type AcquisitionResult = Schemas["AcquisitionResult"];
export type ActionProposal = Schemas["ActionProposal"];
export type AskResult = Schemas["AskResult"];
export type ChatRequest = Schemas["ChatRequest"];
/** What one event of an answer that is being written says. */
export type ChatStreamEvent = Schemas["ChatStreamEvent"];
export type ChatThread = Schemas["ChatThread"];
export type EvidenceCard = Schemas["EvidenceCard"];
export type ExecutionResult = Schemas["ExecutionResult"];
export type Group = Schemas["Group"];
export type GroupMode = Schemas["GroupMode"];
export type ItemData = Schemas["ItemData"];
export type ItemNeed = Schemas["ItemNeed"];
export type ItemNode = Schemas["ItemNode"];
export type LlmProfile = Schemas["LlmProfile"];
export type MapSpot = Schemas["MapSpot"];
export type PlaceCard = Schemas["PlaceCard"];
export type PlaceChoice = Schemas["PlaceChoice"];
export type PlaceData = Schemas["PlaceData"];
export type PreviewApproval = Schemas["PreviewApproval"];
export type PrepReport = Schemas["PrepReport"];
export type ProfileDraft = Schemas["ProfileDraft"];
export type PulseCard = Schemas["PulseCard"];
export type Quest = Schemas["QuestSummary"];
export type QuickGuide = Schemas["QuickGuide"];
export type RunSummary = Schemas["RunSummary"];
export type FirstAction = Schemas["FirstAction"];
export type ReconcileReport = Schemas["ReconcileReport"];
export type Requirement = Schemas["Requirement"];
export type Route = Schemas["Route"];
export type Routine = Schemas["Routine"];
export type RouteTravel = Schemas["RouteTravel"];
export type RoutineBoard = Schemas["RoutineBoard"];
export type Run = Schemas["Run"];
export type RunStep = Schemas["RunStep"];
export type Session = Schemas["Session"];
export type Status = Schemas["Status"];
export type SyncStatus = Schemas["SyncStatus"];
export type ServerHealth = Schemas["Health"];
export type ThreadDetail = Schemas["ThreadDetail"];
export type ThreadMessage = Schemas["ThreadMessage"];
export type TravelOption = Schemas["TravelOption"];
export type TravelUnlock = Schemas["TravelUnlock"];
/** By key. Null is "nobody has said". */
export type UnlockAnswers = Record<string, boolean | null>;
export type WikiArticle = Schemas["WikiArticle"];
export type WikiData = Schemas["WikiData"];
export type WishlistItem = Schemas["WishlistItem"];

/** A failed request, carrying the server's own explanation. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
  ) {
    super(message);
    this.name = "ApiError";
  }

  /** Someone else, or another tab, changed the record first. */
  get isConflict(): boolean {
    return this.status === 409;
  }

  get isSignedOut(): boolean {
    return this.status === 401; // whoever sent it: this server, or a sign-in proxy before it
  }

  /** The server is from before there was such a request, going by it not having said why. 405 is
   * from where the web client is served, which answers to all the rest. */
  get isUnknownRequest(): boolean {
    return this.code === "unknown" && [404, 405].includes(this.status);
  }
}

function describe(body: unknown, status: number): { message: string; code: string } {
  if (typeof body === "object" && body !== null) {
    if ("error" in body) {
      const { message, code } = body.error as { message: string; code: string };
      return { message, code };
    }
    if ("detail" in body && Array.isArray(body.detail)) {
      const problems = body.detail as { msg: string }[];
      return { message: problems.map((p) => p.msg).join(". "), code: "validation_failed" };
    }
  }
  return { message: `The server answered with an error (${status})`, code: "unknown" };
}

const sendToken: Middleware = {
  onRequest({ request }) {
    const token = accessToken.get();
    if (token) request.headers.set("Authorization", `Bearer ${token}`);
  },
};

const throwOnError: Middleware = {
  async onResponse({ response }) {
    if (response.ok) return;
    const body: unknown = await response.json().catch(() => null);
    const { message, code } = describe(body, response.status);
    throw new ApiError(message, response.status, code);
  },
  onError({ error }) {
    // The desktop app knows more about what went wrong than a browser would tell.
    if (error instanceof DesktopError) return new ApiError(error.message, 0, error.code);
    return new ApiError("The workbench server can't be reached", 0, "offline");
  },
};

/**
 * Paths, parameters and bodies are checked against the server's contract. That includes
 * `account_id`: a request that forgets to say which character it is for does not compile.
 */
export const api = createClient<paths>({
  baseUrl: "/",
  fetch: isDesktop ? desktopFetch : undefined,
});
// `desktopFetch` adds the token itself, to tie it to where the request goes.
if (!isDesktop) api.use(sendToken);
api.use(throwOnError);

/** The body of a request that either succeeded or threw. */
export async function data<T>(request: Promise<{ data?: T }>): Promise<T> {
  return (await request).data as T;
}
