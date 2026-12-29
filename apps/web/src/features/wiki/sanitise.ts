/**
 * What of an article may get into this page.
 *
 * The server has cleaned it already (`adapters/wiki_html.py`), but the desktop app also connects
 * to servers over plain HTTP, and this page can do more than any server should be able to. So
 * whatever arrives is only read here: every element that ends up in the page is made here, from a
 * short list, with attributes that were each checked or worked out anew.
 */
import { isOnWiki, wikiUrl } from "./links";

/** Before every id in an article, so that none can be mistaken for one of the app's own. */
export const ID_PREFIX = "wiki-sec-";

const names = (text: string) => new Set(text.trim().split(/\s+/));

/** This list and the next two are the server's as well. A test compares them. */
export const ALLOWED_TAGS = names(`
  p div span h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table thead tbody tfoot tr th td caption
  a img b strong i em u s small sup sub br hr blockquote pre code figure figcaption details
  summary abbr`);

/** Gone together with everything in them. Of any other unknown tag, the contents are kept. */
export const DROPPED_TAGS = names(`
  script style iframe object embed form input textarea select button svg math noscript
  template link meta base head title frame frameset noframes noembed applet xmp plaintext
  audio video canvas map label`);

/** Those that `wiki.css` draws. With any others, an article could pose as part of the app. */
export const KEPT_CLASSES = names(`
  wikitable rsw-infobox infobox-header infobox-subheader infobox-image infobox-padding
  infobox-full-width-content questdetails questdetails-header questdetails-info hatnote
  messagebox thumb tleft tright mw-halign-left mw-halign-right mw-halign-center gallery
  gallerybox gallerytext references reference coins inventory-image table-yes table-no table-na
  table-bg-green table-bg-red table-bg-yellow pullquote`);

const NUMBERS: Record<string, string[]> = {
  td: ["colspan", "rowspan"],
  th: ["colspan", "rowspan"],
  img: ["width", "height"],
  ol: ["start"],
  li: ["value"],
};
const SCOPES = names("col row colgroup rowgroup");
const XHTML = "http://www.w3.org/1999/xhtml";

type Attributes = Record<string, string>;

/** Safe to put into the page as it is. Nothing in `html` is run or loaded on the way. */
export function sanitise(html: string): DocumentFragment {
  const source = new DOMParser().parseFromString(html, "text/html");
  const result = document.createDocumentFragment();
  // What is still to be copied, last first, and where to. No recursion, however deep it nests.
  const waiting: [Node, ParentNode][] = [[source.body, result]];
  for (let next = waiting.pop(); next; next = waiting.pop()) {
    const [node, parent] = next;
    if (node.nodeType === Node.TEXT_NODE) {
      parent.append(node.nodeValue ?? "");
      continue;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) continue;
    const element = node as Element;
    // Not HTML: SVG and MathML, whose elements can have the same names and mean something else.
    if (element.namespaceURI !== XHTML || DROPPED_TAGS.has(element.localName)) continue;
    // Map content comes only from React. No children or other attributes survive a slot.
    if (element.localName === "div" && element.className === "wiki-map-slot") {
      const index = element.getAttribute("data-wiki-map");
      if (index && /^(?:[0-9]|1[0-9]|2[0-3])$/.test(index)) {
        const slot = document.createElement("div");
        slot.className = "wiki-map-slot";
        slot.dataset.wikiMap = index;
        parent.append(slot);
      }
      continue;
    }
    const copy = copyOf(element);
    if (copy) parent.append(copy);
    // `childNodes` could be the name of a form field, but forms are gone by now.
    for (const child of [...element.childNodes].reverse()) waiting.push([child, copy ?? parent]);
  }
  return result;
}

/** Without its contents. Null if only those are kept. */
function copyOf(element: Element): Element | null {
  const tag = element.localName;
  if (!ALLOWED_TAGS.has(tag)) return null;
  const own = tag === "a" ? link(element) : tag === "img" ? image(element) : {};
  if (!own) return null;
  const copy = document.createElement(tag);
  for (const [name, value] of Object.entries({ ...common(element), ...own })) {
    copy.setAttribute(name, value);
  }
  return copy;
}

function common(element: Element): Attributes {
  const tag = element.localName;
  const attributes: Attributes = {};
  const id = element.getAttribute("id");
  if (id?.startsWith(ID_PREFIX)) attributes.id = id;
  const title = element.getAttribute("title");
  if (title) attributes.title = title;
  const classes = [...element.classList].filter((name) => KEPT_CLASSES.has(name));
  if (classes.length > 0) attributes.class = classes.join(" ");
  for (const name of NUMBERS[tag] ?? []) {
    const value = element.getAttribute(name);
    if (value && /^[0-9]{1,4}$/.test(value)) attributes[name] = value;
  }
  const scope = element.getAttribute("scope");
  if (tag === "th" && scope && SCOPES.has(scope)) attributes.scope = scope;
  if (tag === "details" && element.hasAttribute("open")) attributes.open = "";
  return attributes;
}

function link(element: Element): Attributes | null {
  const page = element.getAttribute("data-wiki-page");
  if (page) {
    if (!isTitle(page)) return null;
    const anchor = element.getAttribute("data-wiki-anchor") ?? "";
    return {
      // Worked out from where it leads when it is clicked, so that it can't claim otherwise.
      href: wikiUrl(page, anchor),
      rel: "noopener noreferrer",
      "data-wiki-page": page,
      ...(anchor && { "data-wiki-anchor": anchor }),
    };
  }
  const url = webAddress(element.getAttribute("href"));
  return url && { href: url.href, target: "_blank", rel: "noopener noreferrer" };
}

/** Only the wiki's own pictures: any other server would learn who is reading what. */
function image(element: Element): Attributes | null {
  const url = webAddress(element.getAttribute("src"));
  const isWikis = url && (isOnWiki(url.href) || url.host.endsWith(".runescape.wiki"));
  if (!isWikis || url.protocol !== "https:") return null;
  return {
    src: url.href,
    alt: element.getAttribute("alt") ?? "",
    loading: "lazy",
    decoding: "async",
    referrerpolicy: "no-referrer",
  };
}

/** Somewhere on the web, in full and in plain sight. */
function webAddress(address: string | null): URL | null {
  // Browsers leave some of these out and read a backslash as a slash.
  if (!address || /[\u0000-\u0020\u007f-\u009f\\]/.test(address)) return null;
  if (!/^https?:\/\/[^/]/i.test(address)) return null;
  try {
    const url = new URL(address);
    return url.username || url.password ? null : url;
  } catch {
    return null;
  }
}

/** What MediaWiki could call a page. It only ever becomes part of an address on the wiki. */
const isTitle = (text: string) =>
  text.length <= 255 &&
  !/[\u0000-\u001f\u007f-\u009f<>[\]|{}\\]/.test(text) &&
  !text.split("/").some((part) => part === "." || part === "..");
