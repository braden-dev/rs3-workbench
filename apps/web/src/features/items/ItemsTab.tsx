import { useItemSearch } from "../../api/hooks";
import { useWorkspace } from "../../state/workspace";
import { Empty } from "../../ui/bits";
import { useSettled } from "../../ui/format";
import { Icon } from "../../ui/icons";
import { Acquisition } from "./Acquisition";
import { Wishlist } from "./Wishlist";

export function ItemsTab() {
  const {
    selectedItem: item,
    itemSearchText: text,
    setItemSearchText: setText,
    recentItems,
    openItem: choose,
  } = useWorkspace();
  const q = useSettled(text.trim());
  const search = useItemSearch(q.length > 1 ? q : "");
  const others = recentItems.filter((recent) => recent !== item);
  return (
    <>
      <section className="panel">
        <form
          role="search"
          onSubmit={(event) => {
            event.preventDefault();
            const typed = text.trim();
            if (typed) choose(search.data?.[0]?.ref.name ?? typed);
          }}
        >
          <label className="field">
            <span>Find an item</span>
            <span className="search-box">
              <Icon name="search" />
              <input
                type="search"
                value={text}
                placeholder="Rune bar, super restore, weird gloop…"
                autoComplete="off"
                onChange={(event) => setText(event.target.value)}
              />
            </span>
          </label>
        </form>
        {q.length > 1 && text.trim() !== "" && search.data && (
          <ul className="results">
            {search.data.map(({ ref }) => (
              <li key={`${ref.kind}:${ref.name}`}>
                <button type="button" onClick={() => choose(ref.name)}>
                  {ref.name}
                  {ref.kind === "material" && <small>Invention material</small>}
                </button>
              </li>
            ))}
            {search.data.length === 0 && (
              <li>
                <button type="button" onClick={() => choose(q)}>
                  Nothing saved matches. Open &ldquo;{q}&rdquo; anyway
                </button>
              </li>
            )}
          </ul>
        )}
        {others.length > 0 && (
          <div className="recent-items">
            <h3 id="recent-items">Recent items</h3>
            <ul aria-labelledby="recent-items">
              {others.map((name) => (
                <li key={name}>
                  <button type="button" className="filter" onClick={() => choose(name)}>
                    {name}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
      <section className="panel">
        {item ? (
          <Acquisition key={item} item={item} />
        ) : (
          <Empty>Search for an item to see the best way for this character to get it.</Empty>
        )}
      </section>
      <Wishlist onOpen={choose} />
    </>
  );
}
