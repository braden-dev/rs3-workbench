import { useItemSearch } from "../../api/hooks";
import { useWorkspace, type Subject } from "../../state/workspace";
import { Pending } from "../../ui/bits";
import { Acquisition } from "../items/Acquisition";
import { PlaceCard } from "../map/PlaceCard";
import { wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { QuickLookup } from "./QuickLookup";
import { TravelPanel } from "./Travel";

export function Inspector() {
  const { subject, canGoBack, goBack, closeInspector } = useWorkspace();
  return (
    <section className="panel inspector">
      <header className="inspector-head">
        <h2>Get &amp; Go</h2>
        {canGoBack && (
          <button type="button" className="quiet" onClick={goBack}>
            Back
          </button>
        )}
        {subject && (
          <button type="button" className="quiet" onClick={closeInspector}>
            Clear
          </button>
        )}
      </header>
      {subject ? (
        <SubjectView key={JSON.stringify(subject)} subject={subject} />
      ) : (
        <QuickLookup />
      )}
    </section>
  );
}

function SubjectView({ subject }: { subject: Subject }) {
  switch (subject.kind) {
    case "item":
      return (
        <Acquisition
          item={subject.name}
          initialQuantity={subject.quantity}
          ancestors={subject.ancestors}
        />
      );
    case "travel":
      return <TravelPanel initialPlace={subject.place} />;
    case "place":
      return <PlaceCard name={subject.name} />;
    case "link":
      return <LinkedSubject name={subject.name} />;
  }
}

/** Guides link to items, people and places alike. Known items open as items, the rest on a map. */
function LinkedSubject({ name }: { name: string }) {
  const search = useItemSearch(name);
  if (!search.data) return <Pending error={search.error} onRetry={() => void search.refetch()} />;
  const item = search.data.find((found) => found.match !== "search");
  if (!item) return <PlaceCard name={name} />;
  return (
    <>
      <p>
        <WikiLink url={wikiUrl(name)}>Read about {name}</WikiLink>
      </p>
      <Acquisition item={item.ref.name} />
    </>
  );
}
