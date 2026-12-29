import { memo, useMemo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { EvidenceCard } from "../../api/client";
import { isDesktop } from "../../desktop/bridge";
import { useWorkspace } from "../../state/workspace";
import { INITIAL_VIEW } from "../run/quests";
import { entitiesOf, type Entity } from "./entities";
import { isOnWiki, wikiUrl } from "../wiki/links";
import { WikiLink } from "../wiki/WikiLink";
import { CITATION, idsIn } from "./conversation";

/** Of the web, or nothing. What an AI writes can come from a page that anyone may edit. */
export function webAddress(address: string): string {
  try {
    const url = new URL(address);
    if (url.protocol !== "https:" && url.protocol !== "http:") return "";
    const isWiki = /^(www\.)?runescape\.wiki$/.test(url.host);
    return isWiki ? `https://runescape.wiki${url.pathname}${url.search}${url.hash}` : url.href;
  } catch {
    return ""; // relative to this app, where no answer has any business
  }
}

interface Node {
  type: string;
  value?: string;
  children?: Node[];
  data?: object;
}

/** Makes `<cite>` of what refers to a card. Not within code, where it's only text. */
function remarkCitations() {
  const visit = (node: Node) => {
    node.children = node.children?.flatMap((child): Node[] => {
      if (child.type !== "text") {
        visit(child);
        return [child];
      }
      return child
        .value!.split(CITATION)
        .flatMap((part, index): Node[] =>
          index % 2 === 0
            ? part
              ? [{ type: "text", value: part }]
              : []
            : idsIn(part).map((id) => ({
                type: "citation",
                data: { hName: "cite", hChildren: [{ type: "text", value: id }] },
              })),
        );
    });
  };
  return visit;
}

/** Work on text nodes only, preserving emphasis, citations, existing links and code. */
function mentions(entities: Entity[]) {
  const names = entities.map(({ label }) => label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const pattern = new RegExp(`(?<![\\p{L}\\p{N}_])(?:${names.join("|")})(?![\\p{L}\\p{N}_])`, "giu");
  return () => (root: Node) => {
    const used = new Set<string>();
    function visit(node: Node) {
      if (!node.children || ["link", "linkReference", "code", "inlineCode"].includes(node.type)) return;
      node.children = node.children.flatMap((child): Node[] => {
        if (child.type !== "text" || !child.value) {
          visit(child);
          return [child];
        }
        const parts: Node[] = [];
        let start = 0;
        for (const match of child.value.matchAll(pattern)) {
          const label = match[0];
          const index = entities.findIndex((e) => e.label.toLowerCase() === label.toLowerCase());
          const entity = entities[index];
          if (!entity) continue;
          const destination = JSON.stringify([entity.kind, entity.target, entity.anchor]);
          if (used.has(destination)) continue;
          used.add(destination);
          parts.push({ type: "text", value: child.value.slice(start, match.index) });
          parts.push({
            type: "entity",
            data: {
              hName: "button",
              hProperties: { value: String(index) },
              hChildren: [{ type: "text", value: label }],
            },
          });
          start = match.index + label.length;
        }
        parts.push({ type: "text", value: child.value.slice(start) });
        return parts;
      });
    }
    visit(root);
  };
}

function Mention({ entity, children }: { entity?: Entity; children: React.ReactNode }) {
  const { inspect, setTab, setBrowsing, changeQuestView, setAsideOpen, isNarrow } = useWorkspace();
  if (!entity) return <>{children}</>;
  const { kind, target, anchor } = entity;
  if (kind === "wiki") return <WikiLink url={wikiUrl(target, anchor)}>{children}</WikiLink>;
  const open = () => {
    if (kind !== "quest") return inspect({ kind, name: target });
    changeQuestView({ ...INITIAL_VIEW, text: target });
    setBrowsing(true);
    setTab("run");
    if (isNarrow) setAsideOpen(false);
  };
  return <button type="button" className="link entity" onClick={open}>{children}</button>;
}

function link({ href, children }: { href?: string; children?: React.ReactNode }) {
  if (!href) return <span>{children}</span>;
  if (isOnWiki(href)) return <WikiLink url={href}>{children}</WikiLink>;
  // Nothing but the wiki can be opened from the desktop app, so there it can be copied instead.
  if (isDesktop) {
    return (
      <span>
        {children} <small>({href})</small>
      </span>
    );
  }
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

const heading = ({ children }: { children?: React.ReactNode }) => <h4>{children}</h4>;

/**
 * What the AI wrote, as React elements and never as HTML: any of that in it is left out. Pictures
 * are too, as fetching one would tell its server that this was read.
 */
export const MarkdownText = memo(function MarkdownText({ text, cards }: {
  text: string;
  cards: EvidenceCard[];
}) {
  const entities = useMemo(() => entitiesOf(cards), [cards]);
  const plugins = useMemo(() => [
    remarkGfm, remarkCitations, ...(entities.length ? [mentions(entities)] : []),
  ], [entities]);
  const components = useMemo<Components>(
    () => ({
      a: link,
      button: ({ value, children }) => <Mention entity={entities[Number(value)]}>{children}</Mention>,
      h1: heading,
      h2: heading,
      h3: heading,
      h5: heading,
      h6: heading,
      table: ({ children }) => (
        <div className="chat-table">
          <table>{children}</table>
        </div>
      ),
      cite: ({ children }) => (
        <span className="citation" title={cards.find((card) => card.id === children)?.title}>
          [{children}]
        </span>
      ),
    }),
    [cards, entities],
  );
  return (
    <div className="chat-text">
      <Markdown
        remarkPlugins={plugins}
        components={components}
        disallowedElements={["img"]}
        skipHtml
        urlTransform={webAddress}
      >
        {text}
      </Markdown>
    </div>
  );
});
