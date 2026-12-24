import { useQuery } from "@tanstack/react-query";
import { createContext, useContext, useState, type ReactNode } from "react";
import { ApiError, api, data, type Session } from "../api/client";
import { accessToken } from "../api/token";
import { ConnectionSettings } from "../desktop/ConnectionSettings";
import { Field, Pending } from "../ui/bits";
import { SESSION_KEY, useStartOver } from "./identity";

const SessionContext = createContext<Session | null>(null);

/** Finds out who this browser is to the server, asking for an access token if it's nobody. */
export function SessionProvider({ children }: { children: ReactNode }) {
  const session = useQuery({
    queryKey: SESSION_KEY,
    queryFn: () => data(api.GET("/api/session")),
    // A sign-in proxy can put somebody else at this page without the page being told, so ask
    // whenever they come back to it. `IdentityProvider` acts on a different answer.
    staleTime: 0,
    refetchOnWindowFocus: "always",
  });
  const { error } = session;
  const refusal = error instanceof ApiError && error.isSignedOut ? error.message : null;
  if (refusal !== null || !session.data) {
    return (
      <main className="welcome">
        {refusal !== null ? (
          <SignIn reason={refusal} />
        ) : (
          <Pending error={error} onRetry={() => void session.refetch()} />
        )}
        {/* Also while waiting: a server can take its time to say nothing. The same one stays here
            throughout, so an answer doesn't interrupt whoever is choosing another server. */}
        <ConnectionSettings />
      </main>
    );
  }
  return <SessionContext value={session.data}>{children}</SessionContext>;
}

function SignIn({ reason }: { reason: string }) {
  const startOver = useStartOver();
  const [token, setToken] = useState("");
  return (
    <>
      <h1>RS3 Workbench</h1>
      <p>{reason}.</p>
      <form
        className="inline-form"
        onSubmit={(event) => {
          event.preventDefault();
          accessToken.set(token.trim());
          startOver();
        }}
      >
        <Field label="Access token" hint="From whoever runs this server">
          <input
            required
            type="password"
            autoComplete="current-password"
            value={token}
            onChange={(event) => setToken(event.target.value)}
          />
        </Field>
        <button type="submit" className="primary-action" disabled={!token.trim()}>
          Sign in
        </button>
      </form>
    </>
  );
}

/** Forgets the access token, and everything that was fetched with it. */
export function useSignOut(): (() => void) | null {
  const startOver = useStartOver();
  if (accessToken.get() === null) return null;
  return () => {
    accessToken.clear();
    startOver();
  };
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession needs a SessionProvider");
  return session;
}
