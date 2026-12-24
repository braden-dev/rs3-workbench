import { useQuery } from "@tanstack/react-query";
import { api, data } from "../../api/client";
import { useWorkspace, type Subject } from "../../state/workspace";
import { Empty, Pending } from "../../ui/bits";
import { Acquisition } from "../items/Acquisition";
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
        <Empty>Pick any item or place in a step to see how to get it, or get there.</Empty>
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
    case "link":
      return <LinkedSubject name={subject.name} />;
  }
}

/** Guides link to items, people and places alike. Known items open as items, the rest as places. */
function LinkedSubject({ name }: { name: string }) {
  const search = useQuery({
    queryKey: ["item-search", name],
    queryFn: () => data(api.GET("/api/items/search", { params: { query: { q: name } } })),
  });
  if (!search.data) return <Pending error={search.error} onRetry={() => void search.refetch()} />;
  const item = search.data.find((found) => found.match !== "search");
  return item ? <Acquisition item={item.ref.name} /> : <TravelPanel initialPlace={name} />;
}
