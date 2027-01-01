import {mkdirSync, readFileSync, writeFileSync} from "node:fs";
import {dirname, resolve} from "node:path";
import {fileURLToPath} from "node:url";
import type {Plugin} from "vite";
import {messages, type MessageKey} from "./src/i18nMessages.ts";
import {isPagePath, pageDescription, pageInfo, robotsPolicy} from "./src/pageInfo.ts";

const SITE = "https://formosanbank.github.io/kakarayan";

function escaped(value: string): string {
  return value.replace(/&/gu, "&amp;").replace(/</gu, "&lt;").replace(/"/gu, "&quot;");
}

function catalogue(name: "languages" | "corpora"): {path: string; title: string}[] {
  const file = fileURLToPath(new URL(`./public/api/v1/${name}.json`, import.meta.url));
  const {data} = JSON.parse(readFileSync(file, "utf8")) as {data: {id: string; name: string}[]};
  return data.map((item) => ({path: `/${name}/${item.id}`, title: item.name}));
}

function replaced(html: string, pattern: RegExp, value: string): string {
  if (!pattern.test(html)) throw new Error(`The page shell has no match for ${pattern}`);
  return html.replace(pattern, (_match, before: string, after: string) => `${before}${escaped(value)}${after}`);
}

/**
 * GitHub Pages serves learn.html at /learn. Without these copies every page but the home page is
 * a 404 response that redirects, which search engines and link previews do not follow.
 */
export function staticPages(): Plugin {
  return {
    name: "kakarayan-static-pages", apply: "build",
    writeBundle(options) {
      const output = resolve(options.dir ?? "dist");
      const shell = readFileSync(resolve(output, "index.html"), "utf8");
      const text = (key: MessageKey) => messages.en[key];
      const pages = [
        ...Object.keys(pageInfo).filter(isPagePath).map((path) => ({
          path, title: text(pageInfo[path].title), description: text(pageDescription(path)),
        })),
        ...[...catalogue("languages"), ...catalogue("corpora")].map((page) => ({...page, description: text("site.summary")})),
      ];
      for (const {path, title, description} of pages) {
        if (path === "/") continue;
        let html = replaced(shell, /(<title>)[^<]*(<\/title>)/u, `${title} | Kakarayan`);
        for (const [pattern, value] of [
          [/(<meta\s+name="description"\s+content=")[^"]*(")/u, description],
          [/(<meta\s+name="robots"\s+content=")[^"]*(")/u, robotsPolicy(path)],
          [/(<meta\s+property="og:title"\s+content=")[^"]*(")/u, title],
          [/(<meta\s+property="og:description"\s+content=")[^"]*(")/u, description],
          [/(<meta\s+property="og:url"\s+content=")[^"]*(")/u, `${SITE}${path}`],
          [/(<link\s+rel="canonical"\s+href=")[^"]*(")/u, `${SITE}${path}`],
        ] as const) html = replaced(html, pattern, value);
        const file = resolve(output, `${path.slice(1)}.html`);
        mkdirSync(dirname(file), {recursive: true});
        writeFileSync(file, html);
      }
      const indexed = pages.filter(({path}) => !robotsPolicy(path).startsWith("noindex"));
      writeFileSync(resolve(output, "sitemap.xml"), [
        `<?xml version="1.0" encoding="UTF-8"?>`,
        `<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">`,
        ...indexed.map(({path}) => `  <url><loc>${SITE}${path}</loc></url>`),
        "</urlset>", "",
      ].join("\n"));
    },
  };
}
