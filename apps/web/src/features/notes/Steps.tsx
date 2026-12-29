import { useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, data } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { useNotify } from "../../state/toasts";
import { useWorkspace } from "../../state/workspace";
import { useWiki } from "../wiki/WikiReader";
import {
  useLibrary,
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
  if (s.remaining_xp != null) pieces.push(s.remaining_xp.toLocaleString() + " XP left");
  if (s.percent != null) pieces.push(s.percent + "%");
  return [...pieces, ...s.reasons].join(" · ");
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
            return (
              <button className="note-chip" title={detail(t)} onClick={() => open(t)}>
                {t.label}
                {detail(t) && <small>{detail(t)}</small>}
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

export function Steps({ note }: { note: Note }) {
  const query = useAccountParam();
  const open = useOpen();
  const notify = useNotify();
  const path = { note_id: note.id };
  const expected_version = note.version;
  const change = useAction(
    (action: { step: Step; op: "check" | "wish" | "delete" | "up" | "down" }) => {
      const { step, op } = action;
      const params = { path: { ...path, step_id: step.id }, query };
      if (op === "delete")
        return data(
          api.DELETE("/api/notes/{note_id}/steps/{step_id}", {
            params: { ...params, query: { ...query, expected_version } },
          }),
        );
      if (op === "up" || op === "down") {
        const step_ids = note.steps.map((s) => s.id);
        step_ids.splice(step.position, 1);
        step_ids.splice(step.position + (op === "up" ? -1 : 1), 0, step.id);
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
    },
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
  const next = note.do_next;
  const busy = change.isPending;
  return (
    <>
      {next && (
        <div className="note-row note-next">
          <strong>Do next</strong>
          <span className="note-flex">{next.label}</span>
          <button
            disabled={busy}
            onClick={() =>
              next.kind === "text" ? change.mutate({ step: next, op: "check" }) : open(next)
            }
          >
            {actions[next.kind]}
          </button>
        </div>
      )}
      <section className="panel note-steps">
        <h2>Steps</h2>
        {note.steps.map((step) => (
          <div className="note-step" key={step.id}>
            <input
              type="checkbox"
              aria-label={step.label}
              checked={step.status === "completed"}
              disabled={busy || !step.manual}
              onChange={() => change.mutate({ step, op: "check" })}
            />
            <div className="note-flex">
              <div className="note-row">
                {step.kind === "text" ? (
                  <strong>{step.label}</strong>
                ) : (
                  <button className="link" onClick={() => open(step)}>
                    {step.label}
                  </button>
                )}
                <small>
                  {kinds[step.kind]}
                  {step.wishlist_item_id ? " · Wishlist" : ""}
                </small>
              </div>
              {detail(step) && <small>{detail(step)}</small>}
              <div className="note-row">
                {step.kind !== "text" && (
                  <button className="quiet" onClick={() => open(step)}>
                    {actions[step.kind]}
                  </button>
                )}
                {step.kind === "item" && !step.wishlist_item_id && (
                  <button disabled={busy} onClick={() => change.mutate({ step, op: "wish" })}>
                    + Wishlist
                  </button>
                )}
                {step.kind === "skill" && (
                  <button disabled={goal.isPending} onClick={() => goal.mutate(step)}>
                    Set skill goal
                  </button>
                )}
              </div>
            </div>
            <div className="note-row">
              {(["up", "down", "delete"] as const).map((op) => (
                <button
                  key={op}
                  className="quiet"
                  aria-label={(op === "delete" ? "Delete " : "Move " + op + " ") + step.label}
                  disabled={
                    busy ||
                    (op === "up" && !step.position) ||
                    (op === "down" && step.position === note.total_count - 1)
                  }
                  onClick={() => change.mutate({ step, op })}
                >
                  {{ up: "↑", down: "↓", delete: "×" }[op]}
                </button>
              ))}
            </div>
          </div>
        ))}
        <StepForm note={note} />
      </section>
    </>
  );
}

function StepForm({ note }: { note: Note }) {
  const query = useAccountParam();
  const [kind, setKind] = useState<Draft["kind"]>("text");
  const [text, setText] = useState("");
  const [type, setType] = useState<"level" | "xp">("level");
  const [value, setValue] = useState("1");
  const notes = useLibrary("", kind === "note");
  const local = useTargets(text, !["note", "text", "wiki"].includes(kind));
  const add = useAction(
    (body: Draft) =>
      data(
        api.POST("/api/notes/{note_id}/steps", {
          params: { query, path: { note_id: note.id } },
          body: { ...body, expected_version: note.version },
        }),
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
          placeholder={kind === "text" ? "What needs doing?" : kinds[kind] + " name"}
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
        Add step
      </button>
    </form>
  );
}
