import react from "@vitejs/plugin-react";
import {defineConfig} from "vitest/config";
import {loadEnv} from "vite";
import {staticPages} from "./pagesPlugin.ts";
import {offlineShell} from "./shellPlugin.ts";
import {execFileSync} from "node:child_process";

export default defineConfig(({mode}) => ({
  base: process.env.KAKARAYAN_BASE_PATH ?? "/kakarayan/",
  define: {"import.meta.env.VITE_KAKARAYAN_FRONTEND_COMMIT": JSON.stringify(execFileSync("git", ["rev-parse", "HEAD"], {encoding: "utf8"}).trim())},
  plugins: [react(), offlineShell(), staticPages(), {
    name: "content-policy",
    transformIndexHtml(html, {server}) {
      const apiOrigin = new URL(loadEnv(mode, process.cwd(), "VITE_").VITE_KAKARAYAN_API_URL || "http://127.0.0.1:8000").origin;
      // The dev server injects styles and its refresh script inline. Builds stay strict.
      const policy = server
        ? html.replace("script-src 'self'", "script-src 'self' 'unsafe-inline'").replace("style-src 'self'", "style-src 'self' 'unsafe-inline'")
        : html;
      return {
        html: policy.replace("frame-src https://formosanbank.github.io/FormosanBank/;", `frame-src 'self' https://formosanbank.github.io/FormosanBank/ ${apiOrigin};`),
        // The API is far from most visitors, so connect to it while the app itself still loads.
        tags: [{tag: "link", attrs: {rel: "preconnect", href: apiOrigin, crossorigin: ""}, injectTo: "head-prepend" as const}],
      };
    },
  }],
  build: {
    target: "es2022",
    sourcemap: false,
    chunkSizeWarningLimit: 600,
    rollupOptions: {
      input: {
        app: "index.html",
        notFound: "404.html",
      },
    },
  },
  test: {
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
    environment: "jsdom",
    setupFiles: "./src/test/setup.ts",
    css: true,
    globals: true,
  },
}));
