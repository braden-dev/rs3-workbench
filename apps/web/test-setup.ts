import { configure } from "@testing-library/react";

if (process.env.CI) {
  configure({ asyncUtilTimeout: 3000 });
}

/** jsdom lays nothing out, so nothing ever changes size. Tests that need it to have their own. */
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

/** Nor can it show a dialog, which browsers do by themselves. */
if (typeof HTMLDialogElement !== "undefined") {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
    this.querySelector("button")?.focus();
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
  };
}
