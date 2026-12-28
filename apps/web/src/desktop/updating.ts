/**
 * Whether this app is behind. It has the web client built in, so connecting to a server that has
 * a newer one means looking at an old client, possibly for a newer API.
 */
import { useIsMutating, useMutation, useQuery } from "@tanstack/react-query";
import { api, data } from "../api/client";
import { useNotify } from "../state/toasts";
import { desktop, useDesktop } from "./bridge";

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

export function useUpdate() {
  const isRemote = useDesktop()?.mode === "remote";
  const server = useQuery({
    queryKey: ["server-build"],
    queryFn: async () => readBuild(await data(api.GET("/api/health"))),
    enabled: isRemote,
    staleTime: 10 * 60_000,
    refetchInterval: 30 * 60_000,
  }).data;
  const isServerUpdated = isRemote && !!server && isServerAhead(server);
  const check = useQuery({
    queryKey: ["app-update"],
    queryFn: desktop.checkForUpdate,
    // By itself only if there is a reason to. It asks GitHub, not the workbench.
    enabled: isServerUpdated,
    staleTime: Infinity,
    retry: false,
  });
  const info = check.data;
  return {
    isServerUpdated,
    serverVersion: server?.version,
    info,
    /** One that can be installed right now. */
    version: info?.available && info.configured && info.supported ? info.latest_version : null,
    error: check.error,
    isChecking: check.isFetching,
    checkNow: () => void check.refetch(),
  };
}

const INSTALL = ["install-update"];

/** Ends with the app restarting. It can be started in two places, and both show that it was. */
export function useInstallUpdate() {
  const notify = useNotify();
  const { mutate } = useMutation({
    mutationKey: INSTALL,
    mutationFn: desktop.installUpdate,
    onError: (error) => notify(error),
  });
  return { install: () => mutate(), isInstalling: useIsMutating({ mutationKey: INSTALL }) > 0 };
}
