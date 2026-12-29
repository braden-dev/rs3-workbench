import { createContext, useContext, type MouseEvent, type ReactNode } from "react";
import { desktop, isDesktop } from "../../desktop/bridge";
import { useNotify } from "../../state/toasts";
import { Icon } from "../../ui/icons";
import {
  isOnWiki,
  isPlainClick,
  keepFromScrolling,
  openingOf,
  wikiPlace,
  type Opening,
  type Place,
} from "./links";

/** Opens an article in the app. Null where there is no reader, such as before signing in. */
export const WikiReaderContext = createContext<((place: Place, opening: Opening) => void) | null>(
  null,
);

interface Props {
  url: string;
  /** Only the icon is on screen, and says what it is about to those who can't see it. */
  about?: string;
  /** Optional custom class when wrapping clickable content. */
  className?: string;
  /** The text to click, without an icon. "Wiki" with one if neither this nor `about` is given. */
  children?: ReactNode;
}

/**
 * A link to the wiki that opens here, beside the work, and not in a browser. What would be a new
 * tab there is one here too.
 */
export function WikiLink({ url, about, className, children }: Props) {
  const read = useContext(WikiReaderContext);
  const notify = useNotify();
  const place = wikiPlace(url);
  const isReadable = read !== null && place !== null;
  const label = about && `${about} on the wiki`;
  // The middle button has an event of its own, and never causes the other.
  const follow = (event: MouseEvent<HTMLElement>) => {
    const opening = openingOf(event);
    if (isReadable && opening) {
      event.preventDefault();
      // Not every browser does, and it gets it back later.
      event.currentTarget.focus({ preventScroll: true });
      read(place, opening);
    } else if (isDesktop && isOnWiki(url) && isPlainClick(event)) {
      event.preventDefault();
      desktop.openWikiWindow(url).catch(notify);
    }
  };
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={className ?? (children ? undefined : about ? "wiki-link wiki-link-icon" : "wiki-link")}
      aria-label={label}
      title={label}
      onClick={follow}
      onAuxClick={follow}
      onMouseDown={isReadable ? keepFromScrolling : undefined}
    >
      {children ?? (
        <>
          {!about && "Wiki"}
          <Icon name={isReadable ? "book" : "external-link"} />
        </>
      )}
    </a>
  );
}
