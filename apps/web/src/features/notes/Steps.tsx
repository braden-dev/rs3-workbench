import { useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, data } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { formatNumber } from "../../ui/format";
import { SkillIcon } from "../skilling/Goals";
import { useWiki } from "../wiki/WikiReader";
import {
  useLibrary,
  useOnLatest,
  useTargets,
  type Draft,
  type Link,
  type Note,
  type Step,
  type Target,
} from "./hooks";

const kinds = {
  text: "Task",
  quest: "Quest",
  skill: "Skill",
  item: "Item",
  note: "Sub-note",
  wiki: "Wiki",
  place: "Place",
};
const actions = {
  quest: "Open quest",
  skill: "Skilling →",
  item: "Lookup",
  note: "Open note",
  wiki: "Read Wiki",
  place: "Map",
  text: "Mark done",
};

function useOpen() {
  const work = useWorkspace();
  const wiki = useWiki();
  return ({ kind, target_key: key }: Target) => {
    switch (kind) {
      case "quest":
        work.openQuest(key);
        break;
      case "skill":
        work.selectSkill(key);
        work.setTab("skilling");
        break;
      case "item":
        work.inspect({ kind: "item", name: key });
        break;
      case "note":
        if (/^[a-f0-9-]{36}$/i.test(key)) work.openNote(key);
        break;
      case "place":
        work.inspect({ kind: "place", name: key });
        break;
      case "wiki":
        wiki.read({ page: key }, "here");
        break;
    }
  };
}

function detail(s: Link) {
  const pieces: string[] = [];
  if (s.status !== "manual") pieces.push(s.status.replace("_", " "));
  if (s.guide_total) pieces.push(s.guide_done + "/" + s.guide_total + " guide steps");
  if (s.current_level != null) pieces.push("Level " + s.current_level);
  if (s.remaining_xp != null) pieces.push(formatNumber(Math.round(s.remaining_xp)) + " XP left");
  if (s.percent != null) pieces.push(s.percent + "%");
  return pieces.join(" · ");
}

interface MarkdownNode {
  type: string;
  value?: string;
  children?: MarkdownNode[];
  data?: object;
}

// Let Markdown recognize code spans, fences and existing links first. Only
// ordinary text can become an interactive chip. All offsets are local to JS.
function noteChips(links: Note["links"]) {
  const index = new Map(links.map((link, i) => [link.token, i]));
  const token =
    /\[\[(?:quest|skill|item|note|wiki|place):[^\[\]|\n]{1,200}(?:\|[^\[\]|\n]{1,500})?\]\]/gu;
  function visit(node: MarkdownNode) {
    if (!node.children || ["link", "linkReference", "code", "inlineCode"].includes(node.type))
      return;
    node.children = node.children.flatMap((child): MarkdownNode[] => {
      if (child.type !== "text" || !child.value) {
        visit(child);
        return [child];
      }
      const parts: MarkdownNode[] = [];
      let start = 0;
      for (const match of child.value.matchAll(token)) {
        const i = index.get(match[0]);
        if (i === undefined) continue;
        parts.push({ type: "text", value: child.value.slice(start, match.index) });
        parts.push({ type: "chip", data: { hName: "button", hProperties: { value: String(i) } } });
        start = match.index + match[0].length;
      }
      parts.push({ type: "text", value: child.value.slice(start) });
      return parts;
    });
  }
  return () => visit;
}

export function Body({ note }: { note: Pick<Note, "body_md" | "links"> }) {
  const open = useOpen();
  return (
    <div className="note-body">
      <Markdown
        remarkPlugins={[remarkGfm, noteChips(note.links)]}
        skipHtml
        components={{
          img: ({ alt }) => <span>{alt}</span>,
          button: ({ value }) => {
            const t = note.links[Number(value)];
            if (!t) return null;
            const summary = detail(t);
            return (
              <button
                className="note-chip"
                title={[summary, ...t.reasons].join(" · ")}
                onClick={() => open(t)}
              >
                {t.label}
                {summary && <small>{summary}</small>}
              </button>
            );
          },
          a: ({ href, children }) => {
            return /^https?:\/\//i.test(href ?? "") ? (
              <a href={href} target="_blank" rel="noreferrer">
                {children}
              </a>
            ) : (
              <>{children}</>
            );
          },
        }}
      >
        {note.body_md}
      </Markdown>
    </div>
  );
}

export function Steps({ note, dismiss }: { note: Note; dismiss: () => void }) {
  const query = useAccountParam();
  const open = useOpen();
  const notify = useNotify();
  const path = { note_id: note.id };
  const onLatest = useOnLatest();
  const change = useAction(
    (
      action:
        | { step: Step; op: "check" | "wish" | "delete" }
        | { step: Step; op: "swap"; neighbor: Step },
    ) =>
      onLatest(note, (expected_version) => {
        const { step, op } = action;
        const params = { path: { ...path, step_id: step.id }, query };
        if (op === "delete")
          return data(
            api.DELETE("/api/notes/{note_id}/steps/{step_id}", {
              params: { ...params, query: { ...query, expected_version } },
            }),
          );
        if (op === "swap") {
          // Move one row in its visible group, keeping the other group's slots intact.
          const step_ids = note.steps.map((s) =>
            s.id === step.id ? action.neighbor.id : s.id === action.neighbor.id ? step.id : s.id,
          );
          return data(
            api.PUT("/api/notes/{note_id}/steps/reorder", {
              params: { query, path },
              body: { step_ids, expected_version },
            }),
          );
        }
        return data(
          api.PATCH("/api/notes/{note_id}/steps/{step_id}", {
            params,
            body: {
              expected_version,
              add_to_wishlist: op === "wish",
              checked: op === "check" ? !step.checked : undefined,
            },
          }),
        );
      }),
  );
  const goal = useAction(
    (s: Step) =>
      data(
        api.PUT("/api/skilling/{skill}/goal", {
          params: { query, path: { skill: s.target_key } },
          body: {
            target_type: s.target_level ? "level" : "xp",
            target_value: s.target_level ?? s.target_xp!,
            note: "",
          },
        }),
      ),
    { onSuccess: () => notify("Skill goal saved") },
  );
  const [expanded, setExpanded] = useState(false);
  const remaining = note.steps.filter((step) => step.status !== "completed");
  const completed = note.steps.filter((step) => step.status === "completed");
  const next = note.do_next;
  const busy = change.isPending;

  function row(step: Step, index: number, group: Step[]) {
    const done = step.status === "completed";
    return (
      <div className="note-step" key={step.id} data-status={step.status}>
        {step.manual ? (
          <input
            type="checkbox"
            aria-label={step.label}
            checked={done}
            disabled={busy}
            onChange={() => change.mutate({ step, op: "check" })}
          />
        ) : (
          <span className="note-mark" aria-hidden="true">
            {marks[step.status]}
          </span>
        )}
        {step.kind === "skill" && <SkillIcon skill={step.target_key} />}
        <div className="note-step-main">
          <div className="note-step-title">
            {step.kind === "text" ? (
              <strong>{step.label}</strong>
            ) : (
              <button className="link" title={step.label} onClick={() => open(step)}>
                {step.label}
              </button>
            )}
            <span className="note-kind" data-kind={step.kind}>
              {kinds[step.kind]}
            </span>
          </div>
          <StepMeta step={step} />
        </div>
        {step.kind === "item" && !step.wishlist_item_id && (
          <button
            className="note-extra"
            disabled={busy}
            onClick={() => change.mutate({ step, op: "wish" })}
          >
            + Wishlist
          </button>
        )}
        {step.kind === "skill" && !done && (
          <button
            className="note-extra"
            disabled={goal.isPending}
            onClick={() => goal.mutate(step)}
          >
            Set goal
          </button>
        )}
        <div className="note-controls">
          {(["up", "down", "delete"] as const).map((op) => {
            const neighbor = group[index + (op === "up" ? -1 : 1)];
            return (
              <button
                key={op}
                className="quiet"
                aria-label={(op === "delete" ? "Delete " : "Move " + op + " ") + step.label}
                disabled={busy || (op !== "delete" && !neighbor)}
                onClick={() =>
                  change.mutate(
                    op === "delete" ? { step, op } : { step, op: "swap", neighbor: neighbor! },
                  )
                }
              >
                {{ up: "↑", down: "↓", delete: "×" }[op]}
              </button>
            );
          })}
        </div>
      </div>
    );
  }

  return (
    <section className="panel note-steps" aria-label="Plan steps">
      <header className="note-row">
        <h2>
          Plan steps <small>· {remaining.length} remaining</small>
        </h2>
        {note.steps.length ? (
          <progress aria-label="Plan progress" value={completed.length} max={note.steps.length} />
        ) : (
          <button className="quiet" onClick={dismiss}>
            Cancel
          </button>
        )}
      </header>
      {next && (
        <div className="note-next">
          <span>
            <strong>Do next</strong>
            {next.label}
          </span>
          <button
            className="primary-action"
            disabled={busy}
            onClick={() =>
              next.kind === "text" ? change.mutate({ step: next, op: "check" }) : open(next)
            }
          >
            {actions[next.kind]}
          </button>
        </div>
      )}
      <div>
        {remaining.map(row)}
        {!!completed.length && (
          <>
            <button
              className="quiet note-completed"
              aria-expanded={expanded}
              onClick={() => setExpanded(!expanded)}
            >
              <span aria-hidden="true">{expanded ? "▾" : "▸"}</span> Completed ({completed.length})
            </button>
            {expanded && completed.map(row)}
          </>
        )}
      </div>
      <StepForm note={note} />
    </section>
  );
}

const marks = {
  completed: "✓",
  in_progress: "◐",
  ready: "●",
  locked: "✕",
  unknown: "?",
  manual: "",
};

function compactXp(xp: number) {
  if (xp >= 999_500) return Number((xp / 1_000_000).toFixed(2)) + "M";
  if (xp >= 100_000) return Math.round(xp / 1000) + "k";
  return formatNumber(xp);
}

function StepMeta({ step }: { step: Step }) {
  const [expanded, setExpanded] = useState(false);
  const { status, reasons, current_level, remaining_xp, guide_total, guide_done } = step;
  if (status === "completed") {
    return (
      <small>
        {current_level != null ? "Level " + current_level + " · Complete" : "Completed"}
      </small>
    );
  }
  if (status === "unknown") return <small>Progress unknown</small>;
  if (step.kind === "skill") {
    const xp = Math.round(remaining_xp ?? 0);
    return (
      <small className="note-skill-meta">
        <span>
          Lvl {current_level}
          {step.target_level && " / " + step.target_level}
        </span>
        {step.percent != null && (
          <progress aria-label={step.target_key + " progress"} value={step.percent} max={100} />
        )}
        <span title={formatNumber(xp) + " XP left"}>{compactXp(xp)} XP left</span>
      </small>
    );
  }
  if (status === "locked" && reasons.length) {
    const first = reasons
      .slice(0, 2)
      .map((reason) => reason.replace(/ \(have \d+\)$/, "").replace(/^Needs /, ""));
    return (
      <>
        <button
          className="note-locked"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
          title={reasons.join("\n")}
        >
          <span>Locked · {first.join(", ")}</span>
          {reasons.length > 2 && !expanded && <span>+{reasons.length - 2} more</span>}
          <span aria-hidden="true">{expanded ? "▴" : "▾"}</span>
        </button>
        {expanded && (
          <ul className="note-reasons">
            {reasons.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        )}
      </>
    );
  }
  if (step.kind === "quest")
    return (
      <small className="note-quest-meta">
        {status === "ready" ? "Ready to start" : status === "locked" ? "Locked" : "In progress"}
        {!!guide_total && " · " + guide_done + "/" + guide_total + " guide steps"}
      </small>
    );
  if (step.wishlist_item_id) return <small>On wishlist</small>;
  if (step.percent != null) return <small>{Math.round(step.percent)}% complete</small>;
  return null;
}

function StepForm({ note }: { note: Note }) {
  const query = useAccountParam();
  const [kind, setKind] = useState<Draft["kind"]>("text");
  const [text, setText] = useState("");
  const [type, setType] = useState<"level" | "xp">("level");
  const [value, setValue] = useState("1");
  const notes = useLibrary("", kind === "note");
  const local = useTargets(text, !["note", "text", "wiki"].includes(kind));
  const onLatest = useOnLatest();
  const add = useAction(
    (body: Draft) =>
      onLatest(
        note,
        (expected_version) =>
          data(
            api.POST("/api/notes/{note_id}/steps", {
              params: { query, path: { note_id: note.id } },
              body: { ...body, expected_version },
            }),
          ),
        true,
      ),
    { onSuccess: () => setText("") },
  );
  const name = text.trim();
  const label =
    kind === "note"
      ? notes.data?.find((n) => n.id === text)?.title
      : kind === "skill"
        ? name + " " + value + (type === "xp" ? " XP" : "")
        : name;
  return (
    <form
      className="note-row note-add"
      onSubmit={(e) => {
        e.preventDefault();
        if (!label || !name) return;
        add.mutate({
          kind,
          target_key: kind === "text" ? "" : name,
          checked: false,
          label,
          ...(kind === "skill"
            ? { [type === "xp" ? "target_xp" : "target_level"]: Number(value) }
            : {}),
        });
      }}
    >
      <select
        aria-label="Step type"
        value={kind}
        onChange={(e) => {
          setKind(e.target.value as Draft["kind"]);
          setText("");
        }}
      >
        {Object.entries(kinds).map(([id, label]) => (
          <option key={id} value={id}>
            {label}
          </option>
        ))}
      </select>
      {kind === "note" ? (
        <select
          className="note-flex"
          aria-label="Sub-note"
          required
          value={text}
          onChange={(e) => setText(e.target.value)}
        >
          <option value="">Choose note</option>
          {notes.data
            ?.filter((n) => n.id !== note.id)
            .map((n) => (
              <option key={n.id} value={n.id}>
                {n.title}
              </option>
            ))}
        </select>
      ) : (
        <input
          aria-label="Step name"
          placeholder={kinds[kind] + " name"}
          className="note-flex"
          required
          maxLength={kind === "text" ? 500 : 200}
          list="note-suggestions"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      )}
      <datalist id="note-suggestions">
        {local.data
          ?.filter((t) => t.kind === kind)
          .map((t) => (
            <option key={t.target_key} value={t.target_key}>
              {t.label}
            </option>
          ))}
      </datalist>
      {kind === "skill" && (
        <>
          <select
            aria-label="Skill target"
            value={type}
            onChange={(e) => setType(e.target.value as "level" | "xp")}
          >
            <option value="level">Level</option>
            <option value="xp">XP</option>
          </select>
          <input
            aria-label="Target"
            type="number"
            min={1}
            max={type === "xp" ? 200000000 : 150}
            required
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        </>
      )}
      <button className="primary-action" disabled={!name || add.isPending}>
        + Add step
      </button>
    </form>
  );
}
