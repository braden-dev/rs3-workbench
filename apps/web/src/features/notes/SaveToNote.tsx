import { useRef, useState } from "react";
import { api, data } from "../../api/client";
import { useAction, useAccountParam } from "../../api/hooks";
import { useNotify } from "../../state/toasts";
import { Modal } from "../../ui/Modal";
import { useLibrary, type Draft } from "./hooks";

export function SaveToNote({
  kind,
  name,
  label = name,
}: {
  kind: "quest" | "skill" | "item" | "wiki";
  name: string;
  label?: string;
}) {
  const [show, setShow] = useState(false);
  return (
    <>
      <button className="quiet save-to-note" type="button" onClick={() => setShow(true)}>
        Save to note…
      </button>
      {show && <Save name={name} label={label} kind={kind} close={() => setShow(false)} />}
    </>
  );
}

function Save({
  kind,
  name,
  label,
  close,
}: {
  kind: Draft["kind"];
  name: string;
  label: string;
  close: () => void;
}) {
  const query = useAccountParam();
  const library = useLibrary();
  const notify = useNotify();
  const [id, setId] = useState("");
  const [title, setTitle] = useState(label);
  const [level, setLevel] = useState("1");
  const note = library.data?.find((n) => n.id === id);
  const submitting = useRef(false);
  const save = useAction(
    () => {
      const draft: Draft = {
        kind,
        label: kind === "skill" ? label + " " + level : label,
        target_key: name,
        checked: false,
        target_level: kind === "skill" ? Number(level) : null,
      };
      if (note)
        return data(
          api.POST("/api/notes/{note_id}/steps", {
            params: { query, path: { note_id: id } },
            body: { ...draft, expected_version: note.version },
          }),
        );
      return data(
        api.POST("/api/notes", {
          params: { query },
          body: { title: title.trim(), pinned: false, body_md: "", steps: [draft] },
        }),
      );
    },
    {
      onSuccess: (n) => {
        notify("Saved to " + n.title);
        close();
      },
    },
  );
  return (
    <Modal title="Save to note" onClose={close}>
      <form
        className="notes"
        onSubmit={(e) => {
          e.preventDefault();
          if (submitting.current || save.isPending) return;
          submitting.current = true;
          save.mutate(undefined, {
            onSettled: () => {
              submitting.current = false;
            },
          });
        }}
      >
        <strong>{label}</strong>
        {kind === "skill" && (
          <label>
            Target level{" "}
            <input
              required
              type="number"
              value={level}
              min={1}
              max={name === "Invention" ? 150 : 120}
              onChange={(e) => setLevel(e.target.value)}
            />
          </label>
        )}
        <select aria-label="Destination note" value={id} onChange={(e) => setId(e.target.value)}>
          <option value="">+ New note</option>
          {library.data
            ?.filter((n) => !n.archived)
            .map((n) => (
              <option key={n.id} value={n.id}>
                {n.title}
              </option>
            ))}
        </select>
        {!id && (
          <input
            aria-label="New note title"
            maxLength={200}
            required
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        )}
        <button
          className="primary-action"
          disabled={save.isPending || (id ? !note : !title.trim())}
        >
          Save step
        </button>
      </form>
    </Modal>
  );
}
