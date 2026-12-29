import react from "@vitejs/plugin-react";
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { defineConfig } from "vitest/config";

const ROOT = import.meta.dirname;

/** What the client is built from. The tests don't end up in it. */
function sources(path: string): string[] {
  if (!statSync(join(ROOT, path)).isDirectory()) return [path];
  return readdirSync(join(ROOT, path))
    .flatMap((name) => sources(`${path}/${name}`))
    .filter((file) => !/\.test\.tsx?$/.test(file));
}

/**
 * Names this build. The desktop app has the client built in and compares it with the server's,
 * so both have to get the same name for the same sources, whichever system built them. It goes
 * into the code, and into index.html where the server reads it: a hash of index.html itself
 * couldn't be in the code that index.html names by its hash.
 */
function webBuild(): string {
  const inputs = ["index.html", "package.json", "pnpm-lock.yaml", "vite.config.ts"];
  const files = [...inputs, ...sources("src"), ...sources("public")].sort();
  const hash = createHash("sha256");
  for (const file of files) {
    // Git may have given text files Windows line endings. As Latin-1, any file survives this.
    const content = readFileSync(join(ROOT, file), "latin1").replaceAll("\r\n", "\n");
    hash.update(`${file}\0${content.length}\0${content}`, "latin1");
  }
  return hash.digest("hex").slice(0, 12);
}

export default defineConfig(({ command }) => {
  const { version } = JSON.parse(readFileSync(join(ROOT, "package.json"), "utf8"));
  // Vite puts these into `import.meta.env` and index.html.
  process.env.VITE_WEB_BUILD = command === "build" ? webBuild() : "dev";
  process.env.VITE_APP_VERSION = version;
  return {
    plugins: [react()],
    // The chat is that large, which is why it is loaded apart from the rest.
    build: { chunkSizeWarningLimit: 600 },
    test: { setupFiles: "./test-setup.ts" },
    server: {
      // Host is passed through unchanged, so the API sees same-origin requests in development.
      proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: false } },
    },
  };
});
