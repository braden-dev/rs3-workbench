import type { GuideView } from "../run/displayedRun";
import { useAccount } from "../../state/account";
import type { Subject } from "../../state/workspace";
import { Icon, type IconName } from "../../ui/icons";
import { useGroups } from "../settings/groups";

const MAX_STARTERS = 4;

interface Props {
  run: GuideView | null;
  /** What Lookup has open. */
  subject: Subject | null;
}

/** What a question will be taken to be about, unless it says otherwise. */
export function ContextStrip({ run, subject }: Props) {
  const { rsn } = useAccount();
  const parts: [IconName, string][] = [["user", rsn]];
  if (run) parts.push(["scroll", `${run.title} · ${run.steps_checked} of ${run.steps_total}`]);
  if (subject) parts.push(["search", nameOf(subject)]);
  return (
    <ul className="chat-context" aria-label="The AI knows about">
      {parts.map(([icon, text]) => (
        <li key={icon} title={text}>
          <Icon name={icon} />
          <span>{text}</span>
        </li>
      ))}
    </ul>
  );
}

export const nameOf = (subject: Subject) =>
  subject.kind === "travel" ? subject.place : subject.name;

/** Questions to begin with, going by what is on screen. */
export function Starters({ run, subject, onAsk }: Props & { onAsk: (question: string) => void }) {
  const { group_id } = useAccount();
  const group = useGroups().data?.find((each) => each.id === group_id);
  const item = subject?.kind === "item" ? subject.name : null;
  const questions = [
    ...(item ? [`What is the best way for me to get ${item}?`] : []),
    ...(item && group ? [`Who in ${group.name} can make ${item}?`] : []),
    ...(subject && !item
      ? [`How do I get to ${nameOf(subject)}?`, `What is ${nameOf(subject)}?`]
      : []),
    ...(run && run.steps_total > 0
      ? [`Where do I go for my next step in ${run.title}?`, `What do I still need for ${run.title}?`]
      : []),
    "What quest should I do next?",
    ...(group ? [`How can ${group.name} help me with my wishlist?`] : []),
    "Where is the Grand Exchange?",
  ].slice(0, MAX_STARTERS);
  return (
    <ul className="starters" aria-label="Questions to start with">
      {questions.map((question) => (
        <li key={question}>
          <button type="button" className="filter" onClick={() => onAsk(question)}>
            {question}
          </button>
        </li>
      ))}
    </ul>
  );
}
