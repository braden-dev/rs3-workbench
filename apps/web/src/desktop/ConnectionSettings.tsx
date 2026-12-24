import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Field, StatusChip } from "../ui/bits";
import { desktop, useDesktop, type DesktopState } from "./bridge";

export const CONNECTION_ID = "desktop-connection";

/** Where the workbench runs. Also shown wherever the current one can't be used. */
export function ConnectionSettings() {
  const state = useDesktop();
  return state && <Connection state={state} />;
}

interface Attempts {
  /** Starts one, which ends all earlier ones. The answer says whether it's still wanted. */
  begin: () => () => boolean;
  /** Ends them all: something else was chosen, or typed. */
  abandon: () => void;
}

/**
 * Only the latest attempt to connect may switch, and only while nothing has changed since. A
 * server can take long to answer, and by then its answer may be to a question nobody is asking.
 */
function useAttempts(): Attempts {
  const latest = useRef(0);
  const [attempts] = useState<Attempts>(() => ({
    begin: () => {
      const id = ++latest.current;
      return () => id === latest.current;
    },
    abandon: () => void ++latest.current,
  }));
  useEffect(() => attempts.abandon, [attempts]);
  return attempts;
}

function Connection({ state }: { state: DesktopState }) {
  const [mode, setMode] = useState(state.mode);
  const attempts = useAttempts();
  const choose = (next: DesktopState["mode"]) => {
    attempts.abandon();
    setMode(next);
  };
  return (
    <section className="panel" id={CONNECTION_ID}>
      <header className="panel-head">
        <h2>Desktop &amp; Connection</h2>
        <CurrentConnection state={state} />
      </header>
      <div className="choices" role="radiogroup" aria-label="Where the workbench runs">
        <label>
          <input
            type="radio"
            name="connection"
            checked={mode === "local"}
            onChange={() => choose("local")}
          />
          Run locally (standalone)
        </label>
        <label>
          <input
            type="radio"
            name="connection"
            checked={mode === "remote"}
            onChange={() => choose("remote")}
          />
          Connect to server
        </label>
      </div>
      {mode === "local" ? (
        <LocalForm state={state} attempts={attempts} />
      ) : (
        <ServerForm state={state} attempts={attempts} />
      )}
      <p className="muted">
        Local data is kept in <code className="path">{state.data_dir}</code>
        {state.mode === "remote" && ". It isn't used while you're connected to a server"}.
      </p>
    </section>
  );
}

function CurrentConnection({ state }: { state: DesktopState }) {
  if (state.mode === "remote") return <StatusChip status="met" label={state.target_label} />;
  const isRunning = state.local_status === "running";
  return (
    <StatusChip
      status={isRunning ? "met" : "unmet"}
      label={isRunning ? "Running locally" : "Not running"}
    />
  );
}

function LocalForm({ state, attempts }: { state: DesktopState; attempts: Attempts }) {
  const client = useQueryClient();
  const [llmBaseUrl, setLlmBaseUrl] = useState(state.llm_base_url);
  const start = useMutation({
    mutationFn: () => desktop.connect("local", { llmBaseUrl }),
    // Switching from a server replaces the client. A restart keeps it, but the answers may differ.
    onSuccess: () => client.invalidateQueries(),
  });
  const isRunning = state.mode === "local" && state.local_status === "running";
  const isUnchanged = isRunning && llmBaseUrl.trim() === state.llm_base_url;
  return (
    <form
      className="inline-form"
      onSubmit={(event) => {
        event.preventDefault();
        attempts.begin();
        start.mutate();
      }}
    >
      <p className="muted">
        Everything runs on this computer and only it can use it. Nothing else to install.
      </p>
      <Field
        label="Model server"
        hint="An OpenAI-compatible server, such as llama-swap, LM Studio or Ollama. Empty for none."
      >
        <input
          type="url"
          value={llmBaseUrl}
          placeholder="http://127.0.0.1:8888/v1"
          onChange={(event) => setLlmBaseUrl(event.target.value)}
        />
      </Field>
      {start.error && <p className="notice notice-error">{start.error.message}</p>}
      <button type="submit" className="primary-action" disabled={isUnchanged || start.isPending}>
        {start.isPending ? "Starting…" : isRunning ? "Save and restart" : "Run locally"}
      </button>
    </form>
  );
}

function ServerForm({ state, attempts }: { state: DesktopState; attempts: Attempts }) {
  const [url, setUrl] = useState(state.remote_url ?? "");
  const test = useMutation({ mutationFn: () => desktop.testServer(url) });
  const connect = useMutation({
    // Tested first, so that a typo doesn't replace a connection that works.
    mutationFn: async (isWanted: () => boolean) => {
      const { url: remoteUrl } = await desktop.testServer(url);
      if (!isWanted()) return;
      await desktop.connect("remote", { remoteUrl });
    },
    onMutate: () => test.reset(),
  });
  const isBusy = test.isPending || connect.isPending;
  const error = test.error ?? connect.error;
  return (
    <form
      className="inline-form"
      onSubmit={(event) => {
        event.preventDefault();
        connect.mutate(attempts.begin()); // from this moment, not from when it gets to run
      }}
    >
      <p className="muted">
        Use the workbench on your home server, over your network or Tailscale. If it asks who you
        are, you sign in with your access token next. Nothing runs on this computer then.
      </p>
      <Field label="Server address" hint="Such as http://192.168.1.20:8000">
        <input
          required
          type="url"
          value={url}
          placeholder="https://rs3.tailnet.ts.net"
          onChange={(event) => {
            attempts.abandon();
            setUrl(event.target.value);
            test.reset();
            connect.reset();
          }}
        />
      </Field>
      {error && <p className="notice notice-error">{error.message}</p>}
      {test.data && (
        <p className="notice notice-done">
          RS3 Workbench {test.data.version} answers at {test.data.url}
        </p>
      )}
      <div className="actions">
        <button type="button" disabled={isBusy || !url.trim()} onClick={() => test.mutate()}>
          {test.isPending ? "Testing…" : "Test connection"}
        </button>
        <button type="submit" className="primary-action" disabled={isBusy || !url.trim()}>
          {connect.isPending ? "Connecting…" : "Connect"}
        </button>
      </div>
    </form>
  );
}
