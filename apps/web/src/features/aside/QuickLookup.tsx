import { useState } from "react";
import { useItemSearch } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { useSettled } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { useDisplayedRun } from "../run/displayedRun";
import { stepDetail } from "../run/StepText";

const MAX_FOUND = 6;

/** Where Lookup starts, on any tab: what it is for, and a way to look for something. */
export function QuickLookup() {
  const { inspect } = useWorkspace();
  const [text, setText] = useState("");
  const typed = text.trim();
  const settled = useSettled(typed);
  const q = typed === "" ? "" : settled;
  const found = useItemSearch(q.length > 1 ? q : "").data ?? [];
  return (
    <div className="lookup">
      <p className="muted">
        Click any highlighted person, place, or item in a quest — or search below — to see its map,
        screenshot, sources, or travel.
      </p>
      <form
        role="search"
        className="search-box"
        onSubmit={(event) => {
          event.preventDefault();
          // Finds out by itself whether that is an item or a place.
          if (typed) inspect({ kind: "link", name: typed });
        }}
      >
        <Icon name="search" />
        <input
          type="search"
          aria-label="Find an item, person or place"
          placeholder="An item, a person or a place"
          autoComplete="off"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      </form>
      {q !== "" && (
        <ul className="results">
          {found.slice(0, MAX_FOUND).map(({ ref }) => (
            <li key={`${ref.kind}:${ref.name}`}>
              <button type="button" onClick={() => inspect({ kind: "item", name: ref.name })}>
                <Icon name="pouch" />
                {ref.name}
              </button>
            </li>
          ))}
          <li>
            <button type="button" onClick={() => inspect({ kind: "place", name: q })}>
              <Icon name="map-pin" />
              Find &ldquo;{q}&rdquo; on the map
            </button>
          </li>
          <li>
            <button type="button" onClick={() => inspect({ kind: "travel", place: q })}>
              <Icon name="sparkles" />
              Teleports for &ldquo;{q}&rdquo;
            </button>
          </li>
        </ul>
      )}
      <StepPicks />
    </div>
  );
}

/** What the current step links to, one tap away on a quest page. */
function StepPicks() {
  const { inspect } = useWorkspace();
  const { view: run } = useDisplayedRun();
  const step = run?.steps.find((candidate) => candidate.id === run.active_step_id);
  const pages = new Set(step ? stepDetail(step).links?.map((link) => link.page) : []);
  if (pages.size === 0) return null;
  return (
    <div className="picks">
      <small>In your current step</small>
      <ul>
        {[...pages].map((page) => (
          <li key={page}>
            <button type="button" className="filter" onClick={() => inspect({ kind: "link", name: page })}>
              {page}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
