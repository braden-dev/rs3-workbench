import { useAssistant } from "../chat/enabled";

/** For everyone, unlike which AI it is: that is up to whoever runs the server. */
export function AssistantSettings() {
  const [isOn, setOn] = useAssistant();
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>AI Assistant</h2>
      </header>
      <label className="check">
        <input type="checkbox" checked={isOn} onChange={(event) => setOn(event.target.checked)} />
        <span>
          Show AI Assistant
          <small>
            In this browser only. Quests, Lookup, maps, the wiki, items and routines never need it.
          </small>
        </span>
      </label>
    </section>
  );
}
