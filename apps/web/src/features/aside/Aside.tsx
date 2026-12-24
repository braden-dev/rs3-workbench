import { useWorkspace } from "../../state/workspace";
import { AskBar } from "./AskBar";
import { Inspector } from "./Inspector";

/** Get & Go plus the Ask bar: beside the work on wide screens, a drawer on narrow ones. */
export function Aside() {
  const { isAsideOpen, setAsideOpen } = useWorkspace();
  return (
    <aside className={isAsideOpen ? "aside aside-open" : "aside"} aria-label="Get & Go and Ask">
      <button type="button" className="aside-close" onClick={() => setAsideOpen(false)}>
        Close
      </button>
      <Inspector />
      <AskBar />
    </aside>
  );
}
