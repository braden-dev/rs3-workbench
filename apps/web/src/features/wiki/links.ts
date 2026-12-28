import type { MouseEvent } from "react";

const HOST = "runescape.wiki";

/** An article, or a heading in it. */
export interface Place {
  page: string;
  /** The heading's own id on the wiki. */
  anchor?: string;
}

const encode = (text: string) =>
  encodeURIComponent(text.replaceAll(" ", "_")).replaceAll("%2F", "/").replaceAll("%3A", ":");

export function wikiUrl(page: string, anchor?: string): string {
  return `https://${HOST}/w/${encode(page)}${anchor ? `#${encode(anchor)}` : ""}`;
}

export function isOnWiki(url: string): boolean {
  try {
    return new URL(url).origin === `https://${HOST}`;
  } catch {
    return false;
  }
}

/** The article an address leads to, or null if it's anything else. */
export function wikiPlace(address: string): Place | null {
  if (!isOnWiki(address)) return null;
  const { pathname, search, hash } = new URL(address);
  if (!pathname.startsWith("/w/") || search) return null;
  try {
    const page = decodeURIComponent(pathname.slice(3)).replaceAll("_", " ").trim();
    const anchor = decodeURIComponent(hash.slice(1));
    return page ? { page, ...(anchor && { anchor }) } : null;
  } catch {
    return null; // not percent-encoded as it should be
  }
}

/** Not one that asks for a new tab, which is still the player's to have. */
export const isPlainClick = (event: MouseEvent) =>
  event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
