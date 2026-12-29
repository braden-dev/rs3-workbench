import { memo, useMemo } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { EvidenceCard } from "../../api/client";
import { isDesktop } from "../../desktop/bridge";
import { isOnWiki } from "../wiki/links";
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

const PLUGINS = [remarkGfm, remarkCitations];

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
  const components = useMemo<Components>(
    () => ({
      a: link,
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
    [cards],
  );
  return (
    <div className="chat-text">
      <Markdown
        remarkPlugins={PLUGINS}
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
