import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, data, type LlmProfile, type ProfileDraft } from "../../api/client";
import { useWorkbenchMutation } from "../../state/identity";
import { useNotify } from "../../state/toasts";
import { Field, Pending, StatusChip } from "../../ui/bits";
import { useAssistant } from "../chat/enabled";

type Adapter = ProfileDraft["adapter_type"];

const ADAPTERS: Record<Exclude<Adapter, "null">, { label: string; hint: string }> = {
  openai_compat: {
    label: "OpenAI-compatible server",
    hint: "llama-swap, llama.cpp, Ollama, LM Studio, vLLM, OpenAI or OpenRouter",
  },
  anthropic: { label: "Anthropic API", hint: "Needs ANTHROPIC_API_KEY on the server" },
  cli_subscription: {
    label: "Claude subscription on this computer",
    hint:
      "Only for one person on their own machine, for a character in no group, and only while " +
      "the claude program can be shut off from everything else on it",
  },
};

const NEW_PROFILE: ProfileDraft = {
  name: "",
  adapter_type: "openai_compat",
  base_url: null,
  model: "",
  enable_thinking: false,
  options: { cli: "claude", send_thinking_flag: null },
};

export function ProviderSettings() {
  const client = useQueryClient();
  const notify = useNotify();
  const [isAssistantOn] = useAssistant();
  const [editing, setEditing] = useState<LlmProfile | "new" | null>(null);
  const profiles = useQuery({
    queryKey: ["llm-profiles"],
    queryFn: () => data(api.GET("/api/llm/profiles")),
  });
  const status = useQuery({
    queryKey: ["llm-status"],
    queryFn: () => data(api.GET("/api/llm/status")),
    enabled: isAssistantOn,
  });
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["llm-profiles"] });
    void client.invalidateQueries({ queryKey: ["llm-status"] });
  };
  const byId = (profile_id: string) => ({ params: { path: { profile_id } } });
  const makeDefault = useWorkbenchMutation({
    mutationFn: (id: string) => data(api.POST("/api/llm/profiles/{profile_id}/default", byId(id))),
    onError: (error) => notify(error),
    onSettled: refresh,
  });
  const remove = useWorkbenchMutation({
    mutationFn: (id: string) => data(api.DELETE("/api/llm/profiles/{profile_id}", byId(id))),
    onError: (error) => notify(error),
    onSettled: refresh,
  });

  if (!profiles.data) return <Pending error={profiles.error} onRetry={() => void profiles.refetch()} />;
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>AI Provider</h2>
        {status.data && status.data.profile.adapter_type !== "null" && (
          <StatusChip
            status={status.data.health.ok ? "met" : "unmet"}
            label={status.data.health.ok ? "Connected" : "Not answering"}
          />
        )}
      </header>
      <p className="muted">
        Used by everyone on this server. API keys are set as environment variables, never here.
      </p>
      <ul className="profiles">
        {profiles.data.map((profile) => (
          <li key={profile.id}>
            <label className="check">
              <input
                type="radio"
                name="provider"
                checked={profile.is_default}
                disabled={makeDefault.isPending}
                onChange={() => makeDefault.mutate(profile.id)}
              />
              <span>
                {profile.name}
                <small>
                  {[profile.model, profile.base_url].filter(Boolean).join(" · ") ||
                    (profile.adapter_type === "null" ? "Everything except written answers still works" : "")}
                </small>
              </span>
            </label>
            {!profile.is_builtin && (
              <>
                <button type="button" className="quiet" onClick={() => setEditing(profile)}>
                  Edit
                </button>
                <button type="button" className="quiet" onClick={() => remove.mutate(profile.id)}>
                  Remove
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      {status.data && !status.data.health.ok && (
        <p className="notice notice-error">{status.data.health.detail}</p>
      )}
      {editing ? (
        <ProfileForm
          key={editing === "new" ? "new" : editing.id}
          profile={editing === "new" ? null : editing}
          onClose={() => {
            setEditing(null);
            refresh();
          }}
        />
      ) : (
        <button type="button" onClick={() => setEditing("new")}>
          Add a provider
        </button>
      )}
    </section>
  );
}

function ProfileForm({ profile, onClose }: { profile: LlmProfile | null; onClose: () => void }) {
  const notify = useNotify();
  const [draft, setDraft] = useState<ProfileDraft>(() => {
    if (!profile) return NEW_PROFILE;
    const { name, adapter_type, base_url, model, enable_thinking, options } = profile;
    return { name, adapter_type, base_url, model, enable_thinking, options };
  });
  const set = (changes: Partial<ProfileDraft>) => setDraft((old) => ({ ...old, ...changes }));

  const destinations = useQuery({
    queryKey: ["llm-destinations"],
    queryFn: () => data(api.GET("/api/llm/destinations")),
  });
  const discover = useWorkbenchMutation({
    mutationFn: () =>
      data(api.POST("/api/llm/models", { body: { ...draft, name: draft.name || "Unnamed" } })),
    onSuccess: (models) => {
      if (models.length === 0) notify("That provider doesn't list its models");
      else if (!draft.model && models[0]) set({ model: models[0].id });
    },
    onError: (error) => notify(error),
  });
  const save = useWorkbenchMutation({
    mutationFn: () =>
      profile
        ? data(
            api.PUT("/api/llm/profiles/{profile_id}", {
              params: { path: { profile_id: profile.id } },
              body: draft,
            }),
          )
        : data(api.POST("/api/llm/profiles", { body: draft })),
    onSuccess: onClose,
    onError: (error) => notify(error),
  });

  const isCli = draft.adapter_type === "cli_subscription";
  return (
    <form
      className="inline-form"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <Field label="Name">
        <input required maxLength={80} value={draft.name} onChange={(e) => set({ name: e.target.value })} />
      </Field>
      <Field label="Kind" hint={draft.adapter_type === "null" ? undefined : ADAPTERS[draft.adapter_type].hint}>
        <select
          value={draft.adapter_type}
          onChange={(e) => {
            const adapter_type = e.target.value as Adapter;
            set({ adapter_type, base_url: null, model: "" });
            discover.reset();
          }}
        >
          {Object.entries(ADAPTERS).map(([value, { label }]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </Field>
      {!isCli && (
        <Field
          label="Address"
          hint={
            draft.adapter_type === "openai_compat"
              ? "One of the servers approved in RS3WB_LLM_ALLOWED_URLS, as seen from this one"
              : "Leave empty for Anthropic's own"
          }
        >
          <input
            type="url"
            list="llm-destinations"
            required={draft.adapter_type === "openai_compat"}
            value={draft.base_url ?? ""}
            onChange={(e) => set({ base_url: e.target.value || null })}
          />
          <datalist id="llm-destinations">
            {destinations.data?.map((url) => (
              <option key={url} value={url} />
            ))}
          </datalist>
        </Field>
      )}
      <Field label="Model" hint={isCli ? "Empty uses the program's own default" : "Empty uses the first one listed"}>
        <input list="llm-models" value={draft.model} onChange={(e) => set({ model: e.target.value })} />
        <datalist id="llm-models">
          {discover.data?.map((model) => (
            <option key={model.id} value={model.id}>
              {model.display_name}
            </option>
          ))}
        </datalist>
      </Field>
      {!isCli && (
        <button type="button" disabled={discover.isPending} onClick={() => discover.mutate()}>
          {discover.isPending ? "Asking…" : discover.data ? `Found ${discover.data.length} models` : "List models"}
        </button>
      )}
      <label className="check">
        <input
          type="checkbox"
          checked={draft.enable_thinking}
          onChange={(e) => set({ enable_thinking: e.target.checked })}
        />
        Let it think first (slower, better at harder questions)
      </label>
      <div className="actions">
        <button type="submit" className="primary-action" disabled={save.isPending}>
          Save provider
        </button>
        <button type="button" className="quiet" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  );
}
