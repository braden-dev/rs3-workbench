// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test } from "vitest";
import { WhatsNew } from "./Changelog";
import { APP_VERSION, prepareChangelog, releases } from "./changelog";

const key = "rs3wb:lastSeenChangelogVersion";
beforeEach(() => localStorage.clear());
afterEach(cleanup);

test("a new install is left alone even when sign-in writes a token", () => {
  localStorage.setItem("unrelated", "yes");
  prepareChangelog();
  localStorage.setItem("rs3wb.token", "example");
  render(<WhatsNew />);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(localStorage.getItem(key)).toBe(APP_VERSION);
  expect(releases[0].version).toBe(APP_VERSION);
});

test.each([key, "rs3wb.account", "rs3wb.aside", "rs3wb.token:local"])(
  "returning with %s shows the latest notes once", (state) => {
    localStorage.setItem(state, "0.5.0");
    prepareChangelog();
    render(<WhatsNew />);
    expect(screen.getByRole("dialog").getAttribute("aria-label")).toBe(`What's New in v${APP_VERSION}`);
    expect(screen.queryByText("v0.2.0")).toBeNull();
    fireEvent.click(screen.getByText("View all releases"));
    expect(screen.getByText("v0.2.0")).toBeTruthy();
    expect(localStorage.getItem(key)).not.toBe(APP_VERSION);
    fireEvent.click(screen.getByText("Got it"));
    expect(localStorage.getItem(key)).toBe(APP_VERSION);
    cleanup();
    render(<WhatsNew />);
    expect(screen.queryByRole("dialog")).toBeNull();
  },
);
