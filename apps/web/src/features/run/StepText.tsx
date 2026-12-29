import { useState, type ReactNode } from "react";
import type { RunStep } from "../../api/client";
import { useWorkspace } from "../../state/workspace";
import { Modal } from "../../ui/Modal";
import { WikiLink } from "../wiki/WikiLink";
import { wikiUrl } from "../wiki/links";

interface ReferenceImage {
  file: string;
  caption: string;
  url: string;
  thumb_url: string;
}

interface DialogueChoice {
  option?: number;
  text: string;
}
interface Link {
  page: string;
  label: string;
}
/** What the guide parser puts in a step; plain runs have none of it. */
interface StepDetail {
  images?: ReferenceImage[];
  dialogue?: DialogueChoice[];
  links?: Link[];
  indent?: number;
  note?: boolean;
}

export const stepDetail = (step: RunStep) => step.detail as StepDetail;

/** A step with its wiki links clickable and its chat options as number keys. */
export function StepText({ step, isProminent }: { step: RunStep; isProminent?: boolean }) {
  const { dialogue = [], links = [] } = stepDetail(step);
  return (
    <>
      <p className={isProminent ? "step-title step-title-prominent" : "step-title"}>
        <Linked text={step.title} links={links} />
      </p>
      {isProminent && <StepImages images={stepImages(step)} />}
      {dialogue.length > 0 && (
        <ol className="dialogue" aria-label="Chat options">
          {dialogue.map((choice, index) => (
            <li key={index}>
              {choice.option !== undefined && <kbd>{choice.option}</kbd>}
              <span>{choice.text}</span>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}

/** Turns each link's label, where it first appears in the text, into a button. */
function Linked({ text, links }: { text: string; links: Link[] }) {
  const { inspect } = useWorkspace();
  const parts: ReactNode[] = [];
  let rest = text;
  for (const { page, label } of links) {
    const at = rest.indexOf(label);
    if (at < 0) continue;
    parts.push(
      rest.slice(0, at),
      <button
        key={parts.length}
        type="button"
        className="link entity"
        onClick={() => inspect({ kind: "link", name: page })}
      >
        {label}
      </button>,
    );
    rest = rest.slice(at + label.length);
  }
  return (
    <>
      {parts}
      {rest}
    </>
  );
}

// A server can be untrusted. Build both addresses locally from a single filename.
export function stepImages(step: RunStep): ReferenceImage[] {
  const { images } = stepDetail(step);
  if (!Array.isArray(images)) return [];
  return images.slice(0, 12).flatMap((image) => {
    const file = image?.file;
    if (typeof file !== "string" || file.length > 255 || /[\ud800-\udfff]/u.test(file) ||
        !/^[^\x00-\x1f\x7f/\\:#?%<>|{}\[\]]+\.(png|jpe?g|gif|webp|svg)$/iu.test(file)) return [];
    const name = encodeURIComponent(file).replace(/[!'()*]/g, (ch) =>
      "%" + ch.charCodeAt(0).toString(16).toUpperCase(),
    );
    const url = "https://runescape.wiki/w/Special:FilePath/" + name;
    const caption = typeof image.caption === "string" ? image.caption.slice(0, 300) : "";
    return [{ file, caption, url, thumb_url: url + "?width=640" }];
  });
}

function StepImages({ images }: { images: ReferenceImage[] }) {
  const [shown, setShown] = useState<ReferenceImage | null>(null);
  if (!images.length) return null;
  const close = () => setShown(null);
  return (
    <div className="step-images">
      {images.map((image) => (
        <button key={image.file} type="button" onClick={() => setShown(image)}
          aria-label={`Enlarge ${image.caption || image.file}`}>
          <img src={image.thumb_url} alt={image.caption || image.file} />
          {image.caption && <small>{image.caption}</small>}
        </button>
      ))}
      {shown && (
        <Modal title="Step reference" className="step-lightbox" onClose={close}>
          <div className="step-full-image">
            <img src={shown.url} alt={shown.caption || shown.file} />
          </div>
          <footer>
            {shown.caption && <p>{shown.caption}</p>}
            <span onClick={close}>
              <WikiLink url={wikiUrl("File:" + shown.file)}>View file on the wiki</WikiLink>
            </span>
          </footer>
        </Modal>
      )}
    </div>
  );
}
