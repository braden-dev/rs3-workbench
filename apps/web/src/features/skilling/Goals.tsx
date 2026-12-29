import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { api } from "../../api/client";
import { useAccountParam, useAction } from "../../api/hooks";
import { Modal } from "../../ui/Modal";
import { formatNumber } from "../../ui/format";
import type { Overview, Skill } from "./skillingHelpers";

type Goal = Overview["goals"][number];
type Kind = Goal["target_type"];
export interface Edit { skill: string; type?: Kind }

export function SkillIcon({ skill }: { skill: string }) {
  const [failed, setFailed] = useState("");
  return failed === skill || !/^[A-Za-z]+$/.test(skill)
    ? <span className="skill-icon" aria-hidden="true">{skill[0]}</span>
    : <img className="skill-icon" aria-hidden="true" alt={skill} width="20" height="20" referrerPolicy="no-referrer"
        src={`https://runescape.wiki/images/${skill}-icon.png`} onError={() => setFailed(skill)} />;
}

const target = (goal: Goal) => goal.target_type === "level"
  ? "Level " + goal.target_value : formatNumber(goal.target_value) + " XP";

function formatEta(hours: number): string {
  if (hours < 1) return Math.ceil(hours * 60) + " min";
  if (hours < 48) return formatNumber(Math.ceil(hours)) + " h";
  const days = Math.ceil(hours / 24);
  return days > 365 ? ">1 yr" : formatNumber(days) + " d";
}

function Progress({ goal }: { goal: Goal }) {
  const hours = goal.eta_hours;
  return (
    <>
      <span className="goal-track"><span style={{ width: (goal.progress_pct ?? 0) + "%" }} /></span>
      <small>
        {goal.is_complete ? "Complete" : goal.xp_remaining == null ? "Sync stats for progress"
          : `${formatNumber(goal.xp_remaining)} XP remaining`}
        {goal.progress_pct != null && ` · ${Math.floor(goal.progress_pct * 10) / 10}%`}
      </small>
      {hours != null && <small title="Based on recent synced XP pace">
        ETA {formatEta(hours)}
      </small>}
    </>
  );
}

export function Goals({ goals, edit }: { goals: Goal[]; edit: (draft: Edit) => void }) {
  const [expanded, setExpanded] = useState(false);
  const ordered = [...goals].sort((a, b) => Number(a.is_complete) - Number(b.is_complete)
    || (b.progress_pct ?? -1) - (a.progress_pct ?? -1));
  if (!ordered.length) return null;
  return (
    <section className="goal-strip" aria-label="Skill goals">
      {ordered.slice(0, expanded ? undefined : 4).map((goal) => (
        <button type="button" key={goal.skill} onClick={() => edit({ skill: goal.skill })}>
          <span className="skill-row"><SkillIcon skill={goal.skill} />
            <strong>{goal.skill}</strong> {target(goal)}
          </span>
          <Progress goal={goal} />
          {goal.note && <small className="goal-note" title={goal.note}>{goal.note}</small>}
        </button>
      ))}
      {goals.length > 4 && <button type="button" className="link" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        {expanded ? "Show fewer goals" : `Show all goals (${goals.length})`}
      </button>}
    </section>
  );
}

export function useSaveGoal(close?: () => void) {
  const query = useAccountParam();
  return useAction(async ({ skill, goal }: {
    skill: string;
    goal?: Pick<Goal, "target_type" | "target_value" | "note">;
  }) => {
    const params = { query, path: { skill } };
    if (goal) await api.PUT("/api/skilling/{skill}/goal", { params, body: goal });
    else await api.DELETE("/api/skilling/{skill}/goal", { params });
  }, { onSuccess: close });
}

export function GoalEditor({ draft, overview, close }: {
  draft: Edit; overview: Overview; close: () => void;
}) {
  const [skill, choose] = useState(draft.skill);
  const existing = overview.goals?.find((goal) => goal.skill === skill);
  const [type, setType] = useState(draft.type ?? existing?.target_type ?? "level");
  const change = useSaveGoal(close);
  const max = type === "xp" ? 200_000_000 : skill === "Invention" ? 150 : 120;
  return (
    <Modal className="goal-editor" title={existing ? "Edit goal" : "Set goal"} onClose={close}>
      <form onSubmit={(event) => {
        event.preventDefault();
        const values = new FormData(event.currentTarget);
        change.mutate({ skill, goal: {
          target_type: type, target_value: Number(values.get("target")), note: String(values.get("note")),
        } });
      }}>
        <label className="field">Skill
          <select value={skill} onChange={(event) => {
            const name = event.target.value;
            choose(name);
            setType(overview.goals?.find((goal) => goal.skill === name)?.target_type ?? type);
          }}>
            {overview.skills.map(({ skill }) => <option key={skill}>{skill}</option>)}
          </select>
        </label>
        <div className="skill-pills">
          {(["level", "xp"] as const).map((kind) =>
            <button key={kind} type="button" className="filter" aria-pressed={kind === type}
              onClick={() => setType(kind)}>{kind === "level" ? "Level" : "XP"}</button>)}
        </div>
        <label className="field">Target {type === "level" ? "level" : "XP"}
          {/* Avoid native number spinners when closing a modal in WebKitGTK (see QuantityField). */}
          <input key={skill + type} name="target" inputMode="numeric" required pattern="[0-9]{1,9}"
            onChange={({ currentTarget: field }) => {
              const n = Number(field.value);
              field.setCustomValidity(n >= 1 && n <= max ? "" : "Enter a number from 1 to " + formatNumber(max));
            }}
            placeholder={"1 – " + formatNumber(max)}
            defaultValue={existing?.target_type === type ? existing.target_value : undefined} />
        </label>
        <label className="field">Note (optional)
          <input key={skill} name="note" maxLength={120} defaultValue={existing?.note} />
        </label>
        <footer className="actions">
          {existing && <button type="button" disabled={change.isPending}
            onClick={() => change.mutate({ skill })}>Clear goal</button>}
          <button className="primary-action" disabled={change.isPending}>Save goal</button>
        </footer>
      </form>
    </Modal>
  );
}

type Position = { x: number; y: number; menu: boolean };

function Floating({ at, dismiss, id, returnFocus, children }: {
  at: Position; dismiss: () => void; id: string; returnFocus?: () => void; children: ReactNode;
}) {
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = box.current!;
    el.style.left = Math.max(6, Math.min(at.x, innerWidth - el.offsetWidth - 6)) + "px";
    const flip = at.y + el.offsetHeight + 6 > innerHeight;
    el.style.top = Math.max(6, flip ? at.y - el.offsetHeight - (at.menu ? 0 : 74) : at.y) + "px";
    if (at.menu) el.querySelector("button")?.focus({ preventScroll: true });
  }, [at]);
  useEffect(() => {
    const away = (event: Event) => {
      if (!(event.target instanceof Node) || !box.current?.contains(event.target)) dismiss();
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        dismiss();
        if (at.menu) returnFocus?.();
      }
    };
    window.addEventListener("pointerdown", away);
    window.addEventListener("click", away);
    window.addEventListener("scroll", away, true);
    window.addEventListener("keydown", escape);
    window.addEventListener("resize", dismiss);
    return () => {
      window.removeEventListener("pointerdown", away);
      window.removeEventListener("click", away);
      window.removeEventListener("scroll", away, true);
      window.removeEventListener("keydown", escape);
      window.removeEventListener("resize", dismiss);
    };
  }, [at.menu, dismiss, returnFocus]);
  return createPortal(
    <div ref={box} id={id} role={at.menu ? "group" : "tooltip"} className="skill-float"
      onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) dismiss(); }}>
      {children}
    </div>, document.body,
  );
}

export function SkillTile({ row, selected, select, edit, goal, chart, clear }: {
  row: Skill; selected: boolean; select: () => void; edit: (draft: Edit) => void;
  goal?: Goal; chart: () => void; clear: () => void;
}) {
  const { skill, level, current_xp, xp_to_next } = row;
  const id = useId();
  const tileRef = useRef<HTMLButtonElement>(null);
  const [at, setAt] = useState<Position | null>(null);
  const dismiss = () => setAt(null);
  const restoreFocus = () => tileRef.current?.focus({ preventScroll: true });
  const preview = (el: HTMLElement) => {
    const rect = el.getBoundingClientRect();
    setAt((old) => old?.menu ? old : { x: rect.left, y: rect.bottom + 6, menu: false });
  };
  const action = (label: string, run: () => void) =>
    <button type="button" onClick={() => { dismiss(); run(); }}>{label}</button>;
  return (
    <>
      <button ref={tileRef} type="button" aria-pressed={selected} aria-describedby={at && !at.menu ? id : undefined}
        onMouseEnter={(e) => preview(e.currentTarget)} onFocus={(e) => preview(e.currentTarget)}
        onMouseLeave={() => { if (!at?.menu) dismiss(); }}
        onBlur={() => setAt((old) => old?.menu ? old : null)}
        onClick={select} onContextMenu={(event) => {
          event.preventDefault();
          const rect = event.currentTarget.getBoundingClientRect();
          setAt({ x: event.clientX || rect.left, y: event.clientY || rect.bottom, menu: true });
        }}>
        <span className="skill-name">
          <SkillIcon skill={skill} /><span>{skill}</span><strong>{level ?? "—"}</strong>
        </span>
        <small>
          {row.is_members_skill ? "Members" : "F2P"}
          {row.is_elite && " · Elite"}
          {row.is_lowest && <span className="skill-low"> · Lowest</span>}
          {goal && <span className="skill-low"> · Goal</span>}
        </small>
        {row.ready_quest_xp_count > 0 &&
          <span className="skill-xp">{formatNumber(row.ready_quest_xp_total)} quest XP</span>}
      </button>
      {at && <Floating at={at} dismiss={dismiss} id={id} returnFocus={restoreFocus}>
        <strong>{skill} · Level {level ?? "—"}</strong>
        {at.menu ? <>
          {action("Set level goal", () => edit({ skill, type: "level" }))}
          {action("Set XP goal", () => edit({ skill, type: "xp" }))}
          {goal && action("Edit goal", () => edit({ skill }))}
          {goal && action("Clear goal", clear)}
          {action("Show in XP chart", chart)}
        </> : <>
          <span>{current_xp == null ? "Stats not synced" : formatNumber(current_xp) + " XP"}</span>
          {xp_to_next != null && <span>{formatNumber(xp_to_next)} XP to next level</span>}
          {goal && <><strong>{target(goal)}</strong><Progress goal={goal} /></>}
        </>}
      </Floating>}
    </>
  );
}
