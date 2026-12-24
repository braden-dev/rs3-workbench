import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";
import { accessToken } from "./token";

type Schemas = components["schemas"];

export type Account = Schemas["Account"];
export type AccountMode = Schemas["AccountMode"];
export type AcquisitionResult = Schemas["AcquisitionResult"];
export type ActionProposal = Schemas["ActionProposal"];
export type AskResult = Schemas["AskResult"];
export type EvidenceCard = Schemas["EvidenceCard"];
export type Group = Schemas["Group"];
export type GroupMode = Schemas["GroupMode"];
export type ItemNeed = Schemas["ItemNeed"];
export type ItemNode = Schemas["ItemNode"];
export type LlmProfile = Schemas["LlmProfile"];
export type PreviewApproval = Schemas["PreviewApproval"];
export type PrepReport = Schemas["PrepReport"];
export type ProfileDraft = Schemas["ProfileDraft"];
export type PulseCard = Schemas["PulseCard"];
export type ReconcileReport = Schemas["ReconcileReport"];
export type Requirement = Schemas["Requirement"];
export type Route = Schemas["Route"];
export type Routine = Schemas["Routine"];
export type RoutineBoard = Schemas["RoutineBoard"];
export type Run = Schemas["Run"];
export type RunStep = Schemas["RunStep"];
export type Session = Schemas["Session"];
export type Status = Schemas["Status"];
export type TravelOption = Schemas["TravelOption"];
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
  onError() {
    return new ApiError("The workbench server can't be reached", 0, "offline");
  },
};

/**
 * Paths, parameters and bodies are checked against the server's contract. That includes
 * `account_id`: a request that forgets to say which character it is for does not compile.
 */
export const api = createClient<paths>({ baseUrl: "/" });
api.use(sendToken, throwOnError);

/** The body of a request that either succeeded or threw. */
export async function data<T>(request: Promise<{ data?: T }>): Promise<T> {
  return (await request).data as T;
}
