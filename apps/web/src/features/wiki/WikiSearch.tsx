import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { api, data } from "../../api/client";
import { Icon } from "../../ui/icons";
import { openingOf, wikiPlace, type Opening, type Place } from "./links";

export function WikiSearch({ onRead }: { onRead: (place: Place, opening: Opening) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState(false);
  const title = text.trim();
  const visible = expanded && title !== "";
  useEffect(() => {
    if (!visible) return;
    const timer = window.setTimeout(() => setQuery(title), 300);
    return () => window.clearTimeout(timer);
  }, [title, visible]);
  const hits = useQuery({
    queryKey: ["wiki-search", query],
    queryFn: ({ signal }) => data(api.GET("/api/wiki/search", {
      params: { query: { q: query } }, signal,
    })),
    enabled: visible && query === title,
    staleTime: 60_000,
    retry: false,
  });

  function open(page: string, opening: Opening) {
    if (opening === "here") {
      setExpanded(false);
      setText("");
    }
    onRead(wikiPlace(page) ?? { page }, opening);
  }

  function choose(event: MouseEvent, page: string) {
    const opening = openingOf(event);
    if (!opening) return;
    event.preventDefault();
    open(page, opening);
  }

  return (
    <form className="wiki-search" role="search" aria-label="RuneScape Wiki"
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setExpanded(false);
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape" && visible) {
          event.preventDefault();
          event.stopPropagation();
          input.current?.focus();
          setExpanded(false);
        }
      }}
      onSubmit={(event) => {
        event.preventDefault();
        if (title) open(title, "here");
      }}
    >
      <div className="search-box">
        <Icon name="search" />
        <input ref={input} type="search" aria-label="Search RS3 Wiki" placeholder="Search RS3 Wiki"
          autoComplete="off" maxLength={120} value={text}
          onFocus={() => setExpanded(true)}
          onChange={(event) => { setText(event.target.value); setExpanded(true); }} />
      </div>
      {visible && (
        <div className="wiki-results" onMouseDown={(event) => {
          // WebKit can blur the field before firing click. Keep the results mounted.
          if (event.button === 0 || event.button === 1) event.preventDefault();
        }}>
          {query !== title || hits.isPending ? <p role="status">Searching…</p>
            : hits.error ? <p role="status">Search unavailable. Press Enter to try this title directly.</p>
            : !hits.data.length ? <p role="status">No matches. Press Enter to try this title directly.</p>
            : hits.data.map((hit) => (
              <div key={hit.title}>
                <button type="button" className="quiet"
                  onClick={(event) => choose(event, hit.title)}
                  onAuxClick={(event) => choose(event, hit.title)}>
                  <strong>{hit.title}</strong>
                  {hit.snippet && <small>{hit.snippet}</small>}
                </button>
                <button type="button" className="icon-button quiet" title="Open in new tab"
                  aria-label={`Open ${hit.title} in new tab`} onClick={() => open(hit.title, "new-tab")}>
                  <Icon name="plus" />
                </button>
              </div>
            ))}
        </div>
      )}
    </form>
  );
}
