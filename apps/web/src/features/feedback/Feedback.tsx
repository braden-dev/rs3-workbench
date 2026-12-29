import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, data } from "../../api/client";
import type { components } from "../../api/schema";
import { isDesktop } from "../../desktop/bridge";
import { useAccounts } from "../../state/account";
import { useIsCurrent, useWorkbenchMutation } from "../../state/identity";
import { useNotify } from "../../state/toasts";
import { Field, Segmented } from "../../ui/bits";
import { Icon } from "../../ui/icons";
import { Modal } from "../../ui/Modal";
import { APP_VERSION } from "../changelog/changelog";
import { captureView, readScreenshot } from "./screenshot";

type Draft = components["schemas"]["ReportDraft"];
const KINDS = [
  { id: "bug", label: "Bug report", icon: "bug" },
  { id: "feedback", label: "Feedback / idea", icon: "feedback" },
] as const;

function diagnostics(tab: string) {
  return {
    app_version: APP_VERSION,
    web_build: import.meta.env.VITE_WEB_BUILD,
    mode: isDesktop ? "desktop" : "web",
    tab,
    viewport: `${window.innerWidth} × ${window.innerHeight}`,
  };
}

export function needsFeedbackUpdate(error: unknown) {
  return error instanceof ApiError && error.isUnknownRequest;
}
export const UPDATE_MESSAGE = "Update the workbench server to v0.6.0 or later to use feedback.";

export function summary(context: Record<string, string>) {
  return [
    context.app_version && `v${context.app_version}`,
    context.web_build && `build ${context.web_build}`,
    context.mode, context.tab, context.viewport,
  ].filter(Boolean).join(" · ");
}

interface Capture {
  image: string | null;
  context: ReturnType<typeof diagnostics>;
}

export function FeedbackButton({ tab }: { tab: string }) {
  const [capture, setCapture] = useState<Capture | null>(null);
  const [busy, setBusy] = useState(false);
  const isCurrent = useIsCurrent();
  async function open() {
    setBusy(true);
    const context = diagnostics(tab);
    // Never leave the form waiting for an unsupported canvas or a slow WebView.
    const image = await Promise.race([
      captureView(),
      new Promise<null>((resolve) => window.setTimeout(() => resolve(null), 2500)),
    ]);
    if (!isCurrent()) return;
    setBusy(false);
    setCapture({ image, context });
  }
  return (
    <>
      <button type="button" className="icon-button quiet" title="Send feedback or report a bug"
        aria-label="Send feedback or report a bug" disabled={busy} aria-busy={busy} onClick={open}>
        <Icon name="feedback" size={18} />
      </button>
      {capture && createPortal(
        <ReportForm capture={capture} onClose={() => setCapture(null)} />,
        document.body,
      )}
    </>
  );
}

function ReportForm({ capture, onClose }: { capture: Capture; onClose: () => void }) {
  const { account } = useAccounts();
  const notify = useNotify();
  const client = useQueryClient();
  const [kind, setKind] = useState<Draft["kind"]>("bug");
  const [message, setMessage] = useState("");
  const [image, setImage] = useState(capture.image);
  const [preference, setPreference] = useState<boolean | null>(null);
  const include = !!image && (preference ?? kind === "bug");
  const [reading, setReading] = useState(false);
  const [imageError, setImageError] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const send = useWorkbenchMutation({
    mutationFn: (body: Draft) => data(api.POST("/api/feedback", { body })),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["feedback"] });
      notify("Report sent. Track it in Settings.");
      onClose();
    },
  });
  async function replace(file: File) {
    if (reading || send.isPending) return;
    setReading(true);
    setImageError(false);
    try {
      setImage(await readScreenshot(file));
      setPreference(true);
    } catch {
      setImageError(true);
    } finally {
      setReading(false);
    }
  }
  return (
    <Modal title="Send feedback" className="report-dialog" onClose={onClose} onPaste={(event) => {
        const file = Array.from(event.clipboardData.files ?? []).find((file) => file.type.startsWith("image/"));
        if (file) {
          event.preventDefault();
          void replace(file);
        }
      }}>
      <form onSubmit={(event) => {
        event.preventDefault();
        if (reading || !message.trim() || send.isPending) return;
        send.mutate({ kind, message: message.trim(), context: capture.context,
          account_id: account?.id, screenshot_data_url: include ? image : null });
      }}>
        <Segmented label="Type of report" options={KINDS} value={kind}
          onChange={setKind} />
        <Field label="Details">
          <textarea required maxLength={4000} rows={5} value={message}
            onChange={(event) => setMessage(event.target.value)}
            placeholder={kind === "bug" ? "What happened? What did you expect?" : "What would help you play?"} />
        </Field>
        <div className="attachment">
          <div className="actions">
            <label className="check">
              <input type="checkbox" checked={include} disabled={!image || reading}
                onChange={(event) => setPreference(event.target.checked)} />
              Include screenshot
            </label>
            <input type="file" hidden ref={input} accept="image/png,image/jpeg,image/webp"
              aria-label="Upload screenshot" onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void replace(file);
                event.target.value = "";
              }} />
            <button type="button" disabled={reading} onClick={() => input.current?.click()}>
              {image ? "Replace" : "Upload"}
            </button>
            {image && <button type="button" className="quiet" disabled={reading}
              onClick={() => { setImage(null); setPreference(false); setImageError(false); }}>Remove</button>}
          </div>
          {include && image && <img src={image} alt="Screenshot to send" />}
          <small>{reading ? "Preparing screenshot…" : "Paste with Ctrl+V or upload a PNG, JPEG or WebP. Check for private details before sending."}</small>
          {imageError && <p role="alert">Couldn’t read that picture. Try a PNG, JPEG or WebP up to 16 MiB.</p>}
        </div>
        <small>Sent to this workbench’s administrators · {summary(capture.context)} · {account?.rsn ?? "No character"}</small>
        {send.error && <p role="alert" className="notice notice-error">{needsFeedbackUpdate(send.error) ? UPDATE_MESSAGE : send.error.message}</p>}
        <footer className="actions">
          <button type="button" className="quiet" onClick={onClose}>Cancel</button>
          <button className="primary-action" type="submit" disabled={!message.trim() || reading || send.isPending}>
            {send.isPending ? "Sending…" : "Send report"}
          </button>
        </footer>
      </form>
    </Modal>
  );
}
