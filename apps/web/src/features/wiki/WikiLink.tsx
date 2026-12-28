import { createContext, useContext, type ReactNode } from "react";
import { desktop, isDesktop } from "../../desktop/bridge";
import { useNotify } from "../../state/toasts";
import { Icon } from "../../ui/icons";
import { isOnWiki, isPlainClick, wikiPlace, type Place } from "./links";

/** Opens an article in the app. Null where there is no reader, such as before signing in. */
export const WikiReaderContext = createContext<((place: Place) => void) | null>(null);

interface Props {
  url: string;
  /** Only the icon is on screen, and says what it is about to those who can't see it. */
  about?: string;
  /** The text to click, without an icon. "Wiki" with one if neither this nor `about` is given. */
  children?: ReactNode;
}

/** A link to the wiki that opens here, beside the work, and not in a browser. */
export function WikiLink({ url, about, children }: Props) {
  const read = useContext(WikiReaderContext);
  const notify = useNotify();
  const place = wikiPlace(url);
  const isReadable = read !== null && place !== null;
  const label = about && `${about} on the wiki`;
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={children ? undefined : about ? "wiki-link wiki-link-icon" : "wiki-link"}
      aria-label={label}
      title={label}
      onClick={(event) => {
        if (!isPlainClick(event)) return;
        if (isReadable) {
          event.preventDefault();
          event.currentTarget.focus(); // not every browser does, and it gets it back later
          read(place);
        } else if (isDesktop && isOnWiki(url)) {
          event.preventDefault();
          desktop.openWikiWindow(url).catch(notify);
        }
      }}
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
