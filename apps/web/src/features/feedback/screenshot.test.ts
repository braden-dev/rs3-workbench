// @vitest-environment jsdom
import { expect, test, vi } from "vitest";
import { toCanvas } from "html-to-image";
import { captureView } from "./screenshot";

vi.mock("html-to-image", () => ({ toCanvas: vi.fn() }));

test("capture keeps checklist controls and omits private fields even if drawing fails", async () => {
  const root = document.createElement("div");
  root.id = "root";
  document.body.append(root);
  try {
    vi.mocked(toCanvas).mockRejectedValueOnce(new Error("Canvas unavailable"));
    expect(await captureView()).toBeNull();
    const filter = vi.mocked(toCanvas).mock.calls[0]![1]!.filter!;
    const input = document.createElement("input");
    for (const type of ["text", "password", "email", "search", "file", "checkbox", "radio"]) {
      input.type = type;
      expect(filter(input)).toBe(type === "checkbox" || type === "radio");
    }
    expect(filter(document.createElement("textarea"))).toBe(false);
    expect(filter(document.createElement("img"))).toBe(false);
    const inbox = document.createElement("section");
    inbox.dataset.private = "";
    expect(filter(inbox)).toBe(false);
  } finally {
    root.remove();
  }
});
