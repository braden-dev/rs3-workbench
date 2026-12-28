/** jsdom lays nothing out, so nothing ever changes size. Tests that need it to have their own. */
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};
