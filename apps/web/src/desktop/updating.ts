/**
 * Whether this app is behind: a newer one has been released, or the server it is connected to has
 * moved on. It has the web client built in, so that would mean looking at an old client, possibly
 * for a newer API.
 */
import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { api, data } from "../api/client";
import { notifyAppWide } from "../state/toasts";
import { desktop, useDesktop, type UpdateProgress } from "./bridge";

export interface Build {
  version: string;
  /** Servers from before there were builds to compare don't say. */
  web_build?: string;
}

/** Both are set in `vite.config.ts`. */
export const OWN_BUILD: Build = {
  version: import.meta.env.VITE_APP_VERSION,
  web_build: import.meta.env.VITE_WEB_BUILD,
};

const NO_BUILD = "dev";
const VERSION = /^\d{1,5}\.\d{1,5}\.\d{1,5}(?:[-+][\w.+-]{1,40})?$/;

/**
 * What a server's `/api/health` says about its build, or null if that can't be made out. It may
 * be any version of the workbench, or not one at all, and connecting to another has to go on
 * working whatever it answers.
 */
export function readBuild(health: unknown): Build | null {
  const { version, web_build } = (health ?? {}) as Record<string, unknown>;
  if (typeof version !== "string" || !VERSION.test(version)) return null;
  return typeof web_build === "string" ? { version, web_build } : { version };
}

function compareVersions(a: string, b: string): number {
  const parts = (version: string) => version.split(/[.+-]/, 3).map((part) => Number(part) || 0);
  const [left, right] = [parts(a), parts(b)];
  return left.map((part, i) => part - (right[i] ?? 0)).find((difference) => difference !== 0) ?? 0;
}

/**
 * Whether the server has moved on. Of two builds of one version nobody can tell which is newer,
 * but a server gets rebuilt in between releases, and a released app doesn't.
 */
export function isServerAhead(server: Build, own: Build = OWN_BUILD): boolean {
  const difference = compareVersions(server.version, own.version);
  if (difference !== 0) return difference > 0;
  const builds = [server.web_build, own.web_build];
  if (builds.some((build) => !build || build === NO_BUILD)) return false;
  return server.web_build !== own.web_build;
}

const APP_UPDATE = ["app-update"];
const THIRTY_MINUTES = 30 * 60_000;
const FIFTEEN_MINUTES = 15 * 60_000;
const TEN_MINUTES = 10 * 60_000;
/** A server can be updated a good while before the app that goes with it has been built. */
const FIVE_MINUTES = 5 * 60_000;

/**
 * Looks for a newer app by itself, whichever workbench is in use. If that fails, only the settings
 * say so: nobody asked, and there may just be no internet.
 */
export function useUpdate() {
  const isRemote = useDesktop()?.mode === "remote";
  const server = useQuery({
    queryKey: ["server-build"],
    queryFn: async ({ client, queryKey }) => {
      const build = readBuild(await data(api.GET("/api/health")));
      const before = client.getQueryData<Build | null>(queryKey);
      const wasAhead = !!before && isServerAhead(before);
      // It has moved on since it was last asked, probably to a release. If it never was, the app
      // has only just started, and looks by itself.
      if (before !== undefined && !wasAhead && build && isServerAhead(build)) {
        void client.refetchQueries({ queryKey: APP_UPDATE }, { cancelRefetch: false });
      }
      return build;
    },
    enabled: isRemote,
    staleTime: FIVE_MINUTES,
    refetchInterval: TEN_MINUTES,
  }).data;
  const isServerUpdated = isRemote && !!server && isServerAhead(server);
  const check = useQuery({
    queryKey: APP_UPDATE,
    queryFn: desktop.checkForUpdate, // which asks GitHub, not the workbench
    staleTime: FIFTEEN_MINUTES,
    refetchInterval: ({ state }) =>
      isServerUpdated && !state.data?.available ? FIVE_MINUTES : THIRTY_MINUTES,
    refetchIntervalInBackground: true, // where it is for as long as the game covers it
    refetchOnWindowFocus: true, // only runs when stale (>15 min), so alt-tabbing stays quiet
    retry: false,
    retryOnMount: false, // or opening the settings would replace what went wrong
  });
  const info = check.data;
  return {
    isServerUpdated,
    serverVersion: server?.version,
    info,
    /** The newest one, if this isn't it. */
    version: info?.available ? info.latest_version : null,
    /** Or it has to be done by hand, as with an RPM. */
    canInstall: !!info?.configured && info.supported,
    error: check.error,
    isChecking: check.isFetching,
    checkNow: () => void check.refetch(),
  };
}

/**
 * How far the update has got that is being installed, if one is. There is one app however many
 * places show this, and it goes on with it whichever server or person the page turns to meanwhile.
 */
let progress: UpdateProgress | null = null;
const listeners = new Set<() => void>();

function report(next: UpdateProgress | null): void {
  progress = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/**
 * Ends with the app restarting, or with a message that says why not. That one is for whoever is
 * there by then, since the page can have turned to another server in the meantime.
 */
async function installUpdate(): Promise<void> {
  if (progress) return;
  let hasFailed = false;
  report({ stage: "checking" });
  try {
    await desktop.installUpdate((next) => {
      if (!hasFailed) report(next); // what it was told before it failed can still come after that
    });
  } catch (error) {
    hasFailed = true;
    report(null);
    notifyAppWide(error as Error);
  }
}

/** It can be started in two places, and both show how it goes. */
export function useInstallUpdate() {
  const current = useSyncExternalStore(subscribe, () => progress);
  return { install: () => void installUpdate(), progress: current, isInstalling: current !== null };
}

/** Of the download, from 0 to 100. Null when that can't be said, or for anything else. */
export function percentOf(progress: UpdateProgress): number | null {
  if (progress.stage !== "downloading" || !progress.total) return null;
  return Math.min(100, Math.floor((progress.downloaded / progress.total) * 100));
}
