import { lazy, Suspense } from "react";

/** Apart from everything else, for those who never use it. */
const Chat = lazy(() => import("./Chat").catch(() => ({ default: Unavailable })));

export function ChatPanel() {
  return (
    <Suspense fallback={<Placeholder note="Loading…" />}>
      <Chat />
    </Suspense>
  );
}

const Placeholder = ({ note }: { note: string }) => (
  <section className="panel ask">
    <header className="panel-head">
      <h2>Ask AI</h2>
    </header>
    <p className="empty">{note}</p>
  </section>
);

/** Most likely the server has a newer build by now, without the file that this one asks for. */
const Unavailable = () => (
  <Placeholder note="This couldn’t be loaded. Reload the page to try again." />
);
