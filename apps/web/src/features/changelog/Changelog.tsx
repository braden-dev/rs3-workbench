import { useState } from "react";
import { Modal } from "../../ui/Modal";
import { APP_VERSION, markSeen, prepareChangelog, releases } from "./changelog";

function Notes({ release }: { release: (typeof releases)[number] }) {
  return (
    <dl className="release-notes">
      {(["Added", "Improved", "Fixed"] as const).map((kind) =>
        release[kind] && (
          <div key={kind}>
            <dt>{kind}</dt>
            <dd>{release[kind]}</dd>
          </div>
        ),
      )}
    </dl>
  );
}

function ReleaseDialog({ all = false, onClose }: { all?: boolean; onClose: () => void }) {
  const [history, setHistory] = useState(all);
  return (
    <Modal
      title={history ? "Changelog" : `What's New in v${APP_VERSION}`}
      className="release-dialog"
      onClose={onClose}
    >
      <div className="release-scroll" key={String(history)} tabIndex={0}>
        {history ? releases.map((release) => (
          <section key={release.version}>
            <h3>v{release.version}</h3>
            <Notes release={release} />
          </section>
        )) : <Notes release={releases[0]} />}
      </div>
      <footer className="actions">
        {!all && (
          <button type="button" className="quiet" onClick={() => setHistory(!history)}>
            {history ? "Latest release" : "View all releases"}
          </button>
        )}
        <button type="button" className="primary-action" onClick={onClose}>Got it</button>
      </footer>
    </Modal>
  );
}

export function WhatsNew() {
  const [open, setOpen] = useState(prepareChangelog);
  return open && <ReleaseDialog onClose={() => { markSeen(); setOpen(false); }} />;
}

export function AboutChangelog() {
  const [open, setOpen] = useState(false);
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>About &amp; Changelog</h2>
        <span className="badge">v{APP_VERSION}</span>
      </header>
      <Notes release={releases[0]} />
      <div className="actions">
        <button type="button" onClick={() => setOpen(true)}>View changelog</button>
      </div>
      {open && <ReleaseDialog all onClose={() => setOpen(false)} />}
    </section>
  );
}
