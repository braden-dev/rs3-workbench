import type { EvidenceCard } from "../../api/client";
import { wikiPlace } from "../wiki/links";

export interface Entity {
  kind: "item" | "quest" | "place" | "wiki";
  target: string;
  label: string;
  anchor?: string;
}

/** Use the same recorded evidence for live and reopened answers. No links inferred from prose. */
export function entitiesOf(cards: EvidenceCard[]): Entity[] {
  const known = new Map<string, Entity>();
  function add(kind: Entity["kind"], target?: string | null, label = target, anchor?: string) {
    if (typeof target !== "string" || typeof label !== "string" || !target || label.length < 2
      || label.length > 200 || target.length > 200 || /[\ud800-\udfff]/u.test(target + (anchor ?? ""))) return;
    const key = label.toLowerCase();
    const existing = known.get(key);
    if (known.size >= 48 || (existing && (existing.kind !== "wiki" || kind === "wiki"))) return;
    known.set(key, { kind, target, label, anchor });
  }
  for (const { kind, subject, title, ui_data: ui, facts, url } of cards.slice(0, 48)) {
    if (kind === "quest" || kind === "place" || kind === "item") add(kind, subject);
    if (kind === "travel") add("place", subject);
    if (ui?.kind === "item") {
      add("item", ui.item);
      for (const place of ui.best_route?.locations?.slice(0, 8) ?? []) add("place", place);
    } else if (ui?.kind === "place") {
      add("place", ui.page, ui.title);
      add("place", ui.page);
    } else if (kind === "wiki" || kind === "page") {
      const place = wikiPlace(url ?? "");
      const page = subject ?? place?.page ?? (ui?.kind === "wiki" ? ui.page : null);
      add("wiki", page, page, place?.anchor);
      if (ui?.kind === "wiki") add("wiki", page, ui.title, place?.anchor);
    }
    // Older list cards only recorded names in the formatted rows.
    for (const fact of facts.slice(0, 24)) {
      if (kind === "quest") {
        const quest = fact.match(/^(?:Any skill, so \w+ too: )?(.+?)(?: \(part of .+?\))?: [\d,.]+ (?:\w+ )?XP\b/);
        const ready = fact.match(/^(?:Can be started now|First in the order|Already started): (.+?)(?: \(.*\))?$/);
        add("quest", quest?.[1] ?? ready?.[1]);
        if (fact.startsWith("Start area: ")) add("place", fact.slice(12));
      }
      if (kind === "search" && title.startsWith("Wiki search:") && fact.includes(" — ")) {
        add("wiki", fact.split(" — ")[0]);
      }
    }
  }
  return [...known.values()].sort((a, b) => b.label.length - a.label.length);
}
