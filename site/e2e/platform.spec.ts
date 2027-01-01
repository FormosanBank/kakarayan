import AxeBuilder from "@axe-core/playwright";
import {expect, test, type Page} from "@playwright/test";
import {readFile} from "node:fs/promises";

import type {SearchRecord} from "../src/types";

async function selectFixtureScope(page: Page) {
  await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Amis"});
  await page.getByText("Search options", {exact: true}).click();
  const corpus = page.getByRole("combobox", {name: "Corpus", exact: true}).first();
  const labels = await corpus.locator("option").allTextContents();
  const selected = labels.includes("TestCorpus") ? "TestCorpus" : labels[1];
  if (!selected) throw new Error("The release has no searchable Amis corpus");
  await corpus.selectOption({label: selected});
}

async function expectAccessible(page: Page) {
  const result = await new AxeBuilder({page}).analyze();
  expect(result.violations).toEqual([]);
}

async function disableServiceWorkerForRouting(page: Page) {
  await page.addInitScript(() => {
    Reflect.deleteProperty(Navigator.prototype, "serviceWorker");
  });
}

async function controlGeometry(page: Page) {
  const formosan = await page.getByRole("combobox", {name: "Formosan language"}).boundingBox();
  const query = await page.locator(".search-form__query input").boundingBox();
  const action = await page.locator(".search-form__actions").boundingBox();
  if (!formosan || !query || !action) throw new Error("Search control geometry unavailable");
  return {formosan, query, action};
}

function expectStableGeometry(
  before: Awaited<ReturnType<typeof controlGeometry>>,
  after: Awaited<ReturnType<typeof controlGeometry>>,
) {
  for (const control of ["formosan", "query", "action"] as const) {
    expect(Math.abs(before[control].x - after[control].x)).toBeLessThanOrEqual(1);
    expect(Math.abs(before[control].width - after[control].width)).toBeLessThanOrEqual(1);
  }
}

function silentWav(seconds: number): Buffer {
  const sampleRate = 8_000;
  const dataSize = sampleRate * seconds;
  const result = Buffer.alloc(44 + dataSize, 128);
  result.write("RIFF", 0);
  result.writeUInt32LE(36 + dataSize, 4);
  result.write("WAVEfmt ", 8);
  result.writeUInt32LE(16, 16);
  result.writeUInt16LE(1, 20);
  result.writeUInt16LE(1, 22);
  result.writeUInt32LE(sampleRate, 24);
  result.writeUInt32LE(sampleRate, 28);
  result.writeUInt16LE(1, 32);
  result.writeUInt16LE(8, 34);
  result.write("data", 36);
  result.writeUInt32LE(dataSize, 40);
  return result;
}

test("boot and resource screens show structured loading states", async ({page}) => {
  let releaseMeta = () => undefined;
  const metaGate = new Promise<void>((resolve) => { releaseMeta = resolve; });
  let releaseDownloads = () => undefined;
  const downloadsGate = new Promise<void>((resolve) => { releaseDownloads = resolve; });
  await page.route("**/api/v1/meta.json", async (route) => {
    await metaGate;
    await route.continue();
  });
  await page.route("**/api/v1/downloads.json", async (route) => {
    await downloadsGate;
    await route.continue();
  });
  await page.goto("downloads");
  await expect(page.locator(".loading-state--page")).toContainText("Loading public release");
  await expectAccessible(page);
  releaseMeta();
  await expect(page.getByRole("heading", {level: 1})).toHaveText("Download public data");
  await expect(page.locator(".loading-state--results")).toContainText("Loading downloads");
  await expect(page.locator(".artifact-card")).toHaveCount(0);
  releaseDownloads();
  await expect(page.locator(".loading-state--results")).toBeHidden();
  await expect(page.locator(".download-results strong")).toHaveText(/^\d+$/u);
});

test("the release-pinned shell, routes, and locale switch work", {tag: "@production-smoke"}, async ({page}) => {
  await page.goto("");
  await expect(page.getByRole("heading", {level: 1})).toContainText("FormosanBank");
  await expect(page.locator(".release-pill")).toHaveText(/^fb-\d{8}-[0-9a-f]{7,12}$/u);
  expect(await page.locator(".primary-nav a").allTextContents()).toEqual([
    "Lookup",
    "Learn",
    "Research",
    "Download",
    "Developers",
    "Docs",
  ]);
  const navigationUrls = await page.locator(".primary-nav a").evaluateAll(
    (links) => links.map((link) => (link as HTMLAnchorElement).href),
  );
  expect(navigationUrls.every((url) => !url.includes("#/"))).toBe(true);
  expect(navigationUrls).toContain(new URL("research", page.url()).href);
  await expectAccessible(page);

  await page.getByRole("button", {name: "Traditional Chinese"}).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-Hant");
  await expect(page.getByRole("heading", {level: 1})).toContainText("FormosanBank");
  await page.goto("#/research");
  await expect(page).toHaveURL(/\/kakarayan\/research$/u);
  await expect(page.getByRole("heading", {level: 1})).toHaveText("研究工具");
  await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
    "href",
    new URL("research", page.url()).href,
  );
  await page.reload();
  await expect(page.getByRole("heading", {level: 1})).toHaveText("研究工具");
  await expect(page).toHaveURL(/\/kakarayan\/research$/u);
  await page.getByRole("button", {name: "英文"}).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
});

test("another site cannot operate Kakarayan inside a frame", {tag: "@production-smoke"}, async ({page, baseURL, browserName}) => {
  const embedder = "http://127.0.0.1:4174/";
  const target = new URL("learn?tool=practice&language=lang_amis", baseURL).href;
  // Chromium otherwise blocks a routed page from framing the loopback test server.
  if (browserName === "chromium") {
    await page.context().grantPermissions(["local-network-access"], {origin: embedder});
  }
  const apiRequests: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/v1/releases/") || /hf\.space|huggingface\.co/u.test(request.url())) {
      apiRequests.push(request.url());
    }
  });
  await page.route(embedder, (route) => route.fulfill({
    contentType: "text/html",
    body: `<!doctype html><iframe src="${target}" allow="microphone; clipboard-write"></iframe>`,
  }));
  await page.goto(embedder);
  const framed = page.frameLocator("iframe");
  await expect(framed.getByRole("heading", {name: "Open Kakarayan directly"})).toBeVisible();
  await expect(framed.getByRole("link", {name: "Open Kakarayan"})).toHaveAttribute("target", "_top");
  await expect(framed.locator("button, input, select, textarea")).toHaveCount(0);
  expect(apiRequests).toEqual([]);
});

test("shared links stay inside the app and cannot preload an oversized query", async ({page}) => {
  await page.goto(`?__kakarayan_route=${encodeURIComponent("/../../account/sign-in")}`);
  await expect(page.getByRole("heading", {level: 1})).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/kakarayan/");
  await page.goto(`lookup?type=sentences&q=${"a".repeat(3000)}`);
  await expect(page.getByRole("textbox", {name: /word or phrase/u})).toHaveValue("a".repeat(2048));
});

test("lookup only asks for a translation language when searching Formosan text", async ({page}) => {
  await page.goto("lookup?type=dictionary");

  await expect(page.getByRole("combobox", {name: "Formosan language"})).toHaveValue("lang_amis");
  const searchLanguage = page.getByRole("combobox", {name: "Search text language"});
  await expect(searchLanguage).toHaveValue("formosan");
  await expect(searchLanguage.locator("option")).toContainText(["Amis", "English"]);
  await expect(page.getByRole("combobox", {name: "Translations in"})).toHaveValue("eng");
  await expect(page.locator(".search-form__query input")).toHaveAccessibleName("Amis word");
  await expect(page.locator(".lookup-guide")).toHaveCount(0);

  await searchLanguage.selectOption("translation:eng");
  await expect(page.getByRole("combobox", {name: "Translations in"})).toHaveCount(0);
  await expect(page.getByText("Results language", {exact: true})).toHaveCount(0);
  await expect(page.getByRole("combobox", {name: "Formosan language"})).toHaveValue("lang_amis");
  await expect(page.locator(".search-form__query input")).toHaveAccessibleName(
    "English word or meaning",
  );

  await page.getByRole("button", {name: "Traditional Chinese"}).click();
  await expect(page.getByRole("combobox", {name: "搜尋文字語言"})).toHaveValue("translation:eng");
  await expect(page.getByRole("combobox", {name: "翻譯語言"})).toHaveCount(0);
  await expect(page.getByText("結果語言", {exact: true})).toHaveCount(0);
  await expect(page.getByText("30 秒查詢指南", {exact: true})).toHaveCount(0);
  await expectAccessible(page);
});

test("dialect scope is optional and consistent in lookup and learn", async ({page}) => {
  await page.goto("lookup?type=dictionary");
  await selectFixtureScope(page);
  const lookupDialect = page.getByRole("combobox", {name: "Dialect"});
  await expect(lookupDialect).toHaveValue("");
  await expect(lookupDialect.locator("option")).toContainText(["All dialects", "Xiuguluan"]);
  await lookupDialect.selectOption("Xiuguluan");
  await page.locator(".search-form__query input").fill("lima");
  const dictionaryResponse = page.waitForResponse(/\/dictionary\?/u);
  await page.getByRole("button", {name: "Search", exact: true}).click();
  expect(new URL((await dictionaryResponse).url()).searchParams.get("dialect")).toBe("Xiuguluan");

  await page.goto("lookup?type=sentences");
  await page.getByText("Search options", {exact: true}).click();
  await expect(page.getByRole("combobox", {name: "Dialect"})).toHaveValue("");

  await page.goto("learn?language=lang_amis&tool=lookup");
  const learnDialect = page.getByRole("combobox", {name: "Dialect"});
  await expect(learnDialect).toHaveValue("");
  await expect(learnDialect.locator("option")).toContainText(["All dialects", "Xiuguluan"]);
  await learnDialect.selectOption("Xiuguluan");
  await page.locator(".search-form__query input").fill("lima");
  const learnResponse = page.waitForResponse(/\/dictionary\?/u);
  await page.getByRole("button", {name: "Search", exact: true}).click();
  expect(new URL((await learnResponse).url()).searchParams.get("dialect")).toBe("Xiuguluan");
  await page.getByRole("button", {name: "Sentences", exact: true}).click();
  await expect(page.getByRole("combobox", {name: "Dialect"})).toHaveValue("Xiuguluan");
});

test("production lookup and finite dataset routes respond", {tag: "@production-smoke"}, async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.goto("lookup?type=dictionary");
  await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Amis"});
  await page.getByText("Search options", {exact: true}).click();
  await expect(page.getByRole("radio", {name: "Exact"})).toBeChecked();
  await page.locator(".search-form__query input").fill("lima");
  const dictionaryResponse = page.waitForResponse(/\/dictionary\?/u);
  await page.getByRole("button", {name: "Search", exact: true}).click();
  expect(new URL((await dictionaryResponse).url()).searchParams.get("translation_language")).toBe("eng");
  await expect(page.locator(".dictionary-entry").first()).toBeVisible();

  await page.goto("lookup?type=sentences");
  await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Amis"});
  await page.getByText("Search options", {exact: true}).click();
  await expect(page.getByRole("radio", {name: "Contains"})).toBeChecked();
  await page.locator(".search-form__query input").fill("lima");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(page.locator(".result-card--summary").first()).toBeVisible();

  const corpusLabels = await page.getByRole("combobox", {name: "Corpus"})
    .locator("option").allTextContents();
  const fragmentTranslation = corpusLabels.includes("TestCorpus")
    ? "A fictional translated line."
    : "If we reap the rice, where should we dry it?";
  const exactTranslation = corpusLabels.includes("TestCorpus")
    ? "A fictional translated line"
    : "He saw a\u00a0deer\u00a0there";
  await page.getByRole("combobox", {name: "Search text language"})
    .selectOption({label: "English"});
  await page.locator(".search-form__query input").fill(
    corpusLabels.includes("TestCorpus") ? "fictional translated" : "where should",
  );
  const fragmentResponse = page.waitForResponse(/\/concordance\?/u);
  await page.getByRole("button", {name: "Search", exact: true}).click();
  const fragment = await fragmentResponse;
  expect(fragment.ok()).toBe(true);
  expect(new URL(fragment.url()).searchParams.get("match")).toBe("contains");
  await expect(page.locator(".result-card--summary").filter({hasText: fragmentTranslation}))
    .toBeVisible();

  await page.getByText("Exact", {exact: true}).click();
  await page.locator(".search-form__query input").fill(exactTranslation);
  const exactTranslationResponse = page.waitForResponse(/\/concordance\?/u);
  await page.getByRole("button", {name: "Search", exact: true}).click();
  expect((await exactTranslationResponse).ok()).toBe(true);
  await expect(page.locator(".result-card--summary").first()).toBeVisible();
  await expect(page.locator(".result-card--summary").first())
    .toContainText(corpusLabels.includes("TestCorpus")
      ? "A fictional translated line."
      : "He saw a deer there.");

  await page.goto("research");
  await page.getByRole("textbox", {name: /word or phrase$/iu}).fill("lima");
  const previewResponse = page.waitForResponse(/\/datasets\/preview\?/u);
  await page.getByRole("combobox", {name: "Formosan language", exact: true}).first().selectOption({label: "Amis"});
  const preview = await previewResponse;
  expect(preview.ok()).toBe(true);
  await expect(page.locator(".builder__preview").getByRole("table")).toBeVisible();

  const exportUrl = new URL(preview.url());
  exportUrl.pathname = exportUrl.pathname.replace("/preview", "/export");
  exportUrl.searchParams.set("max_rows", "1");
  exportUrl.searchParams.set("format", "csv");
  const exported = await page.request.get(exportUrl.toString());
  expect(exported.ok()).toBe(true);
  expect(exported.headers()["content-type"]).toContain("text/csv");
  expect((await exported.text()).trim().split("\n")).toHaveLength(2);
  await expectAccessible(page);
});

test("each page has its own file with its own title and address", async ({page}) => {
  for (const [path, title] of [["learn", "Learn"], ["languages/lang_amis", "Amis"]] as const) {
    const html = await readFile(`dist/${path}.html`, "utf8");
    expect(html).toContain(`<title>${title} | Kakarayan</title>`);
    expect(html).toContain(`<link rel="canonical" href="https://formosanbank.github.io/kakarayan/${path}" />`);
    expect(html).toContain('content="index,follow,noai,noimageai"');
    const missing: string[] = [];
    page.on("response", (response) => { if (response.status() >= 400) missing.push(response.url()); });
    await page.goto(path);
    await expect(page).toHaveTitle(`${title} | Kakarayan`);
    await expect(page.locator('link[rel="icon"]')).toHaveAttribute("href", "/kakarayan/icon.svg");
    expect(missing).toEqual([]);
  }
  expect(await readFile("dist/lookup.html", "utf8")).toContain('content="noindex,follow,noai,noimageai"');
});

test("the GitHub Pages fallback restores a clean deep link", async ({page}) => {
  const fallback = await readFile("dist/404.html", "utf8");
  let servedFallback = false;
  await page.route("**/kakarayan/research?language=lang_amis", (route) => {
    servedFallback = true;
    return route.fulfill({status: 404, contentType: "text/html", body: fallback});
  });

  await page.goto("research?language=lang_amis");

  expect(servedFallback).toBe(true);
  await expect(page).toHaveURL(/\/kakarayan\/research\?language=lang_amis$/u);
  await expect(page.getByRole("heading", {level: 1})).toHaveText("Research tools");
  await expect(page.getByRole("combobox", {name: "Formosan language", exact: true}).first()).toHaveValue(
    "lang_amis",
  );
});

test("sentence and reverse dictionary lookup use summaries then on-demand detail", async ({
  page,
}) => {
  await page.route("https://huggingface.co/**", async (route) => {
    await route.fulfill({
      body: silentWav(3),
      contentType: "audio/wav",
      headers: {"Accept-Ranges": "bytes"},
    });
  });
  const requests: string[] = [];
  page.on("request", (request) => requests.push(request.url()));
  await page.goto("lookup?type=sentences");
  await selectFixtureScope(page);
  await page.locator(".search-form__query input").fill("lima");
  await page.getByRole("button", {name: "Search", exact: true}).click();

  const summary = page.locator(".result-card--summary").first();
  await expect(summary).toBeVisible();
  await expect(summary.getByRole("heading", {level: 2})).toBeVisible();
  await expect(summary).toContainText(/lima/iu);
  const summaryBox = await summary.boundingBox();
  const translationBox = await summary.locator(".translation-text").first().boundingBox();
  if (!summaryBox || !translationBox) {
    throw new Error("Sentence summary geometry unavailable");
  }
  expect(translationBox.width).toBeGreaterThan(summaryBox.width * 0.7);
  await expect(summary.locator(".kwic mark")).toHaveText("lima");
  expect(requests.some((url) => url.includes("/concordance?"))).toBe(true);
  expect(requests.some((url) => url.includes("/data/search/"))).toBe(false);
  expect(requests.some((url) => /\/sentences\/[^/?]+$/u.test(url))).toBe(false);

  await summary.getByRole("button", {name: "Open full record"}).click();
  const detail = page.locator(".result-card").first();
  await expect(detail.getByRole("button", {name: "Save to deck"})).toBeVisible();
  expect(requests.some((url) => /\/sentences\/[^/?]+$/u.test(url))).toBe(true);
  await detail.getByText("Audio evidence", {exact: false}).click();
  await expect(detail.locator("audio")).toHaveAttribute(
    "src",
    "https://huggingface.co/datasets/FormosanBank/TestCorpusAudio/resolve/1111111111111111111111111111111111111111/sentence.wav#t=0,2.5",
  );
  await expect(detail.locator("audio")).toHaveAttribute("data-clip-start", "0");
  await expect(detail.locator("audio")).toHaveAttribute("data-clip-end", "2.5");
  await detail.getByText("Source and record details", {exact: true}).click();
  await expect(detail.getByRole("link", {name: "Source XML"})).toHaveAttribute(
    "href",
    /FormosanBank\/blob\/[0-9a-f]{40}\//u,
  );

  await page.goto("lookup?type=sentences&language=lang_amis");
  await page.reload();
  await page.getByRole("combobox", {name: "Search text language"}).selectOption("translation:eng");
  await page.getByText("Search options", {exact: true}).click();
  await page.getByText("Contains", {exact: true}).click();
  await page.locator(".search-form__query input").fill("fictional");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  const reverseSummary = page.locator(".result-card--summary").first();
  await expect(reverseSummary.locator(".translation-text mark")).toHaveText("fictional");

  await page.getByText("Exact", {exact: true}).click();
  await page.locator(".search-form__query input").fill("five.word");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  const tierMatch = page.locator(".result-card--summary").first();
  await expect(tierMatch.locator(".translation-text mark")).toHaveText("five.word");
  await expect(tierMatch.locator(".translation-meta").first()).toContainText("Word");

  await page.goto("lookup?type=dictionary");
  await selectFixtureScope(page);
  await page.getByRole("combobox", {name: "Search text language"}).selectOption("translation:eng");
  await page.locator(".search-form__query input").fill("five");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  const entry = page.locator(".dictionary-entry").first();
  await expect(entry.getByRole("heading", {level: 2})).toContainText("lima");
  await expect(entry).toContainText("English");
  await expect(entry.locator(".dictionary-entry__meaning mark").first()).toHaveText(/five/iu);
  await expectAccessible(page);

  await page.evaluate(async () => {
    await navigator.serviceWorker.ready;
  });
  const cachedUrls = await page.evaluate(async () => {
    const values: string[] = [];
    for (const key of await caches.keys()) {
      const cache = await caches.open(key);
      values.push(...(await cache.keys()).map((request) => request.url));
    }
    return values;
  });
  expect(cachedUrls.some((url) => url.includes("/v1/releases/"))).toBe(false);
});

test("search controls stay fixed when the action label changes", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.goto("lookup?type=dictionary");
  await page.locator(".search-form__query input").fill("lima");
  const button = page.locator(".search-form__actions .button");
  await expect(button).toHaveText("Search");
  const before = await controlGeometry(page);

  let releaseRequest = () => undefined;
  const requestGate = new Promise<void>((resolve) => { releaseRequest = resolve; });
  await page.route(/\/dictionary\?/u, async (route) => {
    await requestGate;
    await route.continue();
  });
  await button.click();
  await expect(button).toHaveText("Searching…");
  await expect(page.getByRole("button", {name: "Cancel", exact: true})).toBeVisible();
  const pending = await controlGeometry(page);
  expectStableGeometry(before, pending);

  releaseRequest();
  await expect(page.locator(".dictionary-entry").first()).toBeVisible();
  await expect(page.getByRole("button", {name: "Cancel", exact: true})).toBeHidden();
  expectStableGeometry(before, await controlGeometry(page));
  await page.unroute(/\/dictionary\?/u);
});

test("a busy lookup fails fast and remains retryable", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  let attempts = 0;
  await page.route(/\/dictionary\?/u, async (route) => {
    attempts += 1;
    if (attempts <= 2) {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        headers: {"Retry-After": "0"},
        body: JSON.stringify({error: {code: "server_busy", message: "busy"}}),
      });
      return;
    }
    await route.continue();
  });
  await page.goto("lookup?type=dictionary");
  await page.locator(".search-form__query input").fill("lima");
  await page.getByRole("button", {name: "Search", exact: true}).click();

  const error = page.locator(".search-feedback .callout--error");
  await expect(error).toContainText("The service is busy");
  await expect(error.getByRole("button", {name: "Try again"})).toBeVisible();
  expect(attempts).toBe(2);

  await error.getByRole("button", {name: "Try again"}).click();
  await expect(page.locator(".dictionary-entry").first()).toBeVisible();
  expect(attempts).toBe(3);
});

test("dictionary examples stay in the learning workspace", async ({page}) => {
  await page.route(/\/dictionary\?/u, async (route) => {
    const response = await route.fetch();
    const body = await response.json() as {items: Array<{display_form: string}>};
    if (body.items[0]) body.items[0].display_form = '"Lima';
    await route.fulfill({response, json: body});
  });
  await page.goto("learn");
  await page.getByRole("combobox", {name: "Search text language"}).selectOption("translation:eng");
  await page.locator(".search-form__query input").fill("five");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  const entry = page.locator(".dictionary-entry").first();
  await expect(entry).toBeVisible();

  const sentenceResponse = page.waitForResponse(/\/concordance\?/u);
  await entry.getByRole("button", {name: "View sentences"}).click();
  const sentenceRequest = new URL((await sentenceResponse).url());

  await expect(page).toHaveURL(/\/kakarayan\/learn\?/u);
  await expect(page.getByRole("button", {name: "Sentences", exact: true})).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(page.locator(".search-form__query input")).toHaveValue("lima");
  expect(sentenceRequest.searchParams.get("direction")).toBe("formosan");
  expect(sentenceRequest.searchParams.get("q")).toBe("lima");
  await expect(page.locator(".result-card--summary").first()).toBeVisible();
});

test("links, lookup types, and record links show their results without another click", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.goto("lookup?type=dictionary&q=lima&language=lang_amis");
  await expect(page.locator(".dictionary-entry").first()).toBeVisible();
  const preflights: string[] = [];
  page.on("request", (request) => { if (request.method() === "OPTIONS") preflights.push(request.url()); });
  await page.getByRole("button", {name: "Sentences", exact: true}).click();
  await expect(page.locator(".result-card--summary").first()).toBeVisible();
  await expect(page.locator(".search-form__query input")).toHaveValue("lima");
  expect(preflights).toEqual([]);

  await page.locator(".result-card--summary").first().getByRole("button", {name: "Open full record"}).click();
  await page.getByText("Source and record details", {exact: true}).click();
  const sentence = await page.locator(".result-card .kwic").first().textContent();
  await page.getByRole("link", {name: "Stable record link"}).click();
  const linked = page.getByRole("region", {name: "Linked record"});
  await expect(linked.locator(".kwic")).toHaveText(sentence ?? "");
  await page.reload();
  await expect(linked.locator(".kwic")).toHaveText(sentence ?? "");
  // A new search is no longer about that record.
  await page.locator(".search-form__query input").fill("waco");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(linked).toHaveCount(0);
});

test("the home page searches either way and remembers the language", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.goto("");
  await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Amis"});
  await page.getByRole("textbox", {name: "Word, or its Chinese meaning"}).fill("lima");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(page.locator(".dictionary-entry h2").first()).toContainText("lima");
  await page.goBack();
  await page.getByRole("textbox", {name: "Word, or its Chinese meaning"}).fill("虛構");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(page.getByRole("combobox", {name: "Search text language"})).toHaveValue("translation:zho");
  await page.getByRole("button", {name: "Sentences", exact: true}).click();
  await expect(page.locator(".result-card--summary").first()).toContainText("虛構測試句");
  await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Atayal"});
  await page.goto("lookup");
  await expect(page.getByRole("combobox", {name: "Formosan language"})).toHaveValue("lang_atayal");
  await page.goto("learn");
  await expect(page.getByRole("combobox", {name: "Formosan language"})).toHaveValue("lang_atayal");
});

test("letters missing from common keyboards can be inserted at the cursor", async ({page}) => {
  for (const [path, name] of [["lookup", "Tsou word"], ["", "Word, or its Chinese meaning"]] as const) {
    await page.goto(path);
    await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Tsou"});
    const query = page.getByRole("textbox", {name});
    await query.fill("mc");
    await query.press("ArrowLeft");
    await page.getByRole("button", {name: "ʉ", exact: true}).click();
    await expect(query).toBeFocused();
    await page.keyboard.type("x");
    await expect(query).toHaveValue("mʉxc");
    await expect(query).toHaveAttribute("autocapitalize", "none");
    await expectAccessible(page);
    await page.getByRole("combobox", {name: "Formosan language"}).selectOption({label: "Amis"});
    await expect(page.getByRole("button", {name: "ʉ", exact: true})).toHaveCount(0);
  }
});

test("an empty Formosan result offers the same words in translations", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.goto("lookup?type=sentences&q=fictional&language=lang_amis");
  await page.getByRole("button", {name: "Search English translations for “fictional”"}).click();
  await expect(page.locator(".result-card--summary").first()).toContainText("A fictional translated line.");
  await expect(page.getByRole("combobox", {name: "Search text language"})).toHaveValue("translation:eng");
});

test("an exact search without results offers longer matches", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.goto("lookup?type=dictionary&q=lim&language=lang_amis");
  await page.getByRole("button", {name: "Search for anything containing “lim”"}).click();
  await expect(page.locator(".dictionary-entry h2").first()).toContainText("lima");
  await expect(page).toHaveURL(/mode=contains/u);
  await expect(page.getByRole("button", {name: /Search for anything containing/u})).toHaveCount(0);
});

test("lookup and record requests never leave stale results on screen", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  let holdSearch = false;
  let releaseSearch = () => undefined;
  const searchGate = new Promise<void>((resolve) => { releaseSearch = resolve; });
  await page.route(/\/concordance\?/u, async (route) => {
    if (holdSearch) await searchGate;
    await route.continue();
  });
  await page.goto("lookup?type=sentences");
  await selectFixtureScope(page);
  await page.locator(".search-form__query input").fill("lima");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(page.locator(".result-card--summary").first()).toBeVisible();

  holdSearch = true;
  await page.locator(".search-form__query input").fill("waco");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(page.locator(".loading-state--results")).toContainText("Searching the corpus");
  await expect(page.locator(".result-card--summary")).toHaveCount(0);

  await page.getByRole("combobox", {name: "Search text language"}).selectOption("translation:eng");
  await expect(page.locator(".result-card--summary")).toHaveCount(0);
  await expect(page.locator(".search-form__query input")).toHaveValue("");
  await expect(page.getByRole("combobox", {name: "Translations in"})).toHaveCount(0);
  await expect(page.getByRole("combobox", {name: "Formosan language"})).toHaveValue("lang_amis");
  releaseSearch();
  await page.waitForTimeout(100);
  await expect(page.locator(".result-card--summary")).toHaveCount(0);

  holdSearch = false;
  await page.getByRole("combobox", {name: "Search text language"}).selectOption("formosan");
  await page.locator(".search-form__query input").fill("waco");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await expect(page.locator(".result-card--summary").first()).toBeVisible();

  let releaseRecord = () => undefined;
  const recordGate = new Promise<void>((resolve) => { releaseRecord = resolve; });
  await page.route(/\/sentences\/[^/?]+$/u, async (route) => {
    await recordGate;
    await route.continue();
  });
  await page.locator(".result-card--summary").first().getByRole("button", {name: "Open full record"}).click();
  await expect(page.locator(".result-card--summary .loading-state")).toContainText("Loading full record");
  releaseRecord();
  await expect(page.getByRole("button", {name: "Save to deck"}).first()).toBeVisible();
});

test("source audio playback stays inside the XML alignment", async ({page}, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-chromium", "Media behavior is exercised once");
  await disableServiceWorkerForRouting(page);
  await page.route(/\/sentences\/[^/?]+$/u, async (route) => {
    const response = await route.fetch();
    const body = await response.json() as SearchRecord;
    const audio = body.audio[0];
    if (!audio) throw new Error("Fixture sentence has no audio evidence");
    audio.playback_urls = [];
    audio.url = "https://klokah.tw/full.wav";
    await route.fulfill({response, json: body});
  });
  await page.route("https://klokah.tw/full.wav", async (route) => {
    await route.fulfill({
      body: silentWav(10),
      contentType: "audio/wav",
      headers: {"Accept-Ranges": "bytes"},
    });
  });

  await page.goto("lookup?type=sentences");
  await selectFixtureScope(page);
  await page.locator(".search-form__query input").fill("lima");
  await page.getByRole("button", {name: "Search", exact: true}).click();
  await page.locator(".result-card--summary").first()
    .getByRole("button", {name: "Open full record"}).click();
  await page.getByText("Audio evidence (1)", {exact: true}).click();

  const player = page.locator(".audio-evidence audio");
  await expect(player).toBeVisible();
  await expect(player).toHaveAttribute("src", "https://klokah.tw/full.wav#t=1.25,3.75");
  await expect(player).toHaveAttribute("data-clip-start", "1.25");
  await expect(player).toHaveAttribute("data-clip-end", "3.75");
  await expect.poll(() => player.evaluate((audio) => (audio as HTMLAudioElement).currentTime))
    .toBeCloseTo(1.25, 1);

  await player.evaluate((audio) => {
    (audio as HTMLAudioElement).currentTime = 0;
  });
  await expect.poll(() => player.evaluate((audio) => (audio as HTMLAudioElement).currentTime))
    .toBeCloseTo(1.25, 1);

  await player.evaluate(async (audio) => {
    const element = audio as HTMLAudioElement;
    // Without sound output, such as on a locked computer, only muted audio plays at full speed.
    element.muted = true;
    element.currentTime = 3.55;
    await element.play();
  });
  await expect.poll(() => player.evaluate((audio) => (audio as HTMLAudioElement).paused))
    .toBe(true);
  expect(await player.evaluate((audio) => (audio as HTMLAudioElement).currentTime))
    .toBeLessThanOrEqual(3.8);
});

test("research preview, finite recipe, export, and summaries share the API", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  let delayPreview = false;
  let trackPreviewConcurrency = false;
  let activePreviews = 0;
  let maximumActivePreviews = 0;
  await page.route(/\/datasets\/preview\?/u, async (route) => {
    if (trackPreviewConcurrency) {
      activePreviews += 1;
      maximumActivePreviews = Math.max(maximumActivePreviews, activePreviews);
    }
    try {
      if (delayPreview) await new Promise((resolve) => setTimeout(resolve, 700));
      await route.continue();
    } finally {
      if (trackPreviewConcurrency) activePreviews -= 1;
    }
  });
  await page.goto("research");
  const language = page.getByRole("combobox", {name: "Formosan language", exact: true}).first();
  await language.selectOption({label: "Amis"});
  const corpus = page.getByRole("combobox", {name: "Corpus", exact: true}).first();
  const labels = await corpus.locator("option").allTextContents();
  if (labels.includes("TestCorpus")) await corpus.selectOption({label: "TestCorpus"});
  await expect(page.locator(".builder__preview").getByRole("table")).toBeVisible();
  await expect(page.locator(".builder__preview th", {hasText: "translation_eng_1"})).toBeVisible();
  await expect(page.locator(".builder__summary")).toContainText("Matching rows");

  delayPreview = true;
  await page.getByRole("textbox", {name: /word or phrase$/iu}).fill("lima");
  await expect(page.locator(".builder__preview-skeleton")).toBeVisible();
  await expect(page.locator(".builder__preview").getByRole("table")).toHaveCount(0);
  await expect(page.locator(".builder__preview-skeleton")).toBeHidden();
  await expect(page.locator(".builder__preview").getByRole("table")).toBeVisible();
  delayPreview = false;

  await page.getByText("Translations", {exact: true}).click();
  await page.getByRole("combobox", {name: "Translation language"}).selectOption("eng");
  await page.getByRole("textbox", {name: /word or phrase$/iu}).fill("five");
  await page.getByRole("combobox", {name: "Match"}).selectOption("contains");
  await expect(page.locator(".builder__summary dd").first()).toHaveText(/^[1-9][\d,]*$/u);

  delayPreview = true;
  trackPreviewConcurrency = true;
  await page.locator(".builder__level-options").getByText("Word", {exact: true}).click();
  await page.locator(".builder__level-options").getByText("Morpheme", {exact: true}).click();
  await expect(page.getByRole("button", {name: "Calculating…"})).toBeDisabled();
  await expect(page.getByRole("button", {name: "Cancel preview"})).toBeVisible();
  await expect(page.locator(".builder__column-tabs").getByRole("tab")).toHaveCount(3);
  await expect(page.locator(".builder__preview-tabs").getByRole("tab")).toHaveCount(3);
  await expect(page.getByRole("button", {name: "Download dataset"})).toBeEnabled();
  expect(maximumActivePreviews).toBe(1);
  delayPreview = false;
  trackPreviewConcurrency = false;

  const recipeDownload = page.waitForEvent("download");
  await page.getByRole("button", {name: "Download recipe"}).click();
  const recipePath = await (await recipeDownload).path();
  if (!recipePath) throw new Error("Recipe download has no local path");
  const recipe = JSON.parse(await readFile(recipePath, "utf8")) as {
    schema_version: string;
    selection: {max_rows: number; record_units: string[]; translation_language: string};
    fields: Record<string, string[]>;
    format: string;
  };
  expect(recipe.selection).toMatchObject({
    max_rows: 1000,
    record_units: ["sentence", "word", "morpheme"],
    translation_language: "eng",
  });
  expect(recipe.schema_version).toBe("2.0.0");
  expect(recipe.fields.sentence).toContain("text_id");
  expect(recipe.fields.sentence).toContain("translations");
  expect(recipe.fields.word).toContain("sentence_id");
  expect(recipe.fields.morpheme).toContain("word_id");
  expect(["csv", "tsv", "jsonl"]).toContain(recipe.format);

  const exportDownload = page.waitForEvent("download");
  await page.getByRole("button", {name: "Download dataset"}).click();
  expect((await exportDownload).suggestedFilename()).toMatch(/\.zip$/u);

  let releaseSummary = () => undefined;
  const summaryGate = new Promise<void>((resolve) => { releaseSummary = resolve; });
  await page.route(/\/summaries\?/u, async (route) => {
    await summaryGate;
    await route.continue();
  });
  // The summary starts with the language chosen in the builder.
  await page.getByRole("tab", {name: "Linguistic summaries"}).click();
  await expect(page.locator(".summaries .loading-state--table")).toContainText("Loading corpus summary");
  releaseSummary();
  const summaryTable = page.locator(".summary-table");
  await expect(summaryTable).toBeVisible();
  const initialCount = await summaryTable.getByRole("columnheader", {name: "Count"}).boundingBox();
  if (!initialCount) throw new Error("Summary count column geometry unavailable");
  for (const label of ["Normalized forms", "Translations", "Distribution", "Source forms"]) {
    await page.getByRole("tab", {name: label, exact: true}).click();
    const currentCount = await summaryTable.getByRole("columnheader", {name: "Count"}).boundingBox();
    if (!currentCount) throw new Error(`Summary count column geometry unavailable for ${label}`);
    expect(Math.abs(currentCount.x - initialCount.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(currentCount.width - initialCount.width)).toBeLessThanOrEqual(1);
  }
});

test("summary scopes survive reload, history, and builder edits", async ({page}) => {
  const loaded = page.waitForResponse(/\/summaries\?/u);
  await page.goto("research?view=summaries&language=lang_amis&summary_dialect=Xiuguluan&summary_table=normalized");
  await expect(page.locator(".summaries").getByRole("combobox", {name: "Language", exact: true})).toHaveValue("lang_amis");
  await expect(page.locator(".summaries").getByRole("combobox", {name: "Dialect", exact: true})).toHaveValue("Xiuguluan");
  expect(new URL((await loaded).url()).searchParams.get("dialect")).toBe("Xiuguluan");
  await expect(page.locator(".summary-table").getByRole("columnheader", {name: "Normalized forms"})).toBeVisible();
  await page.getByRole("tab", {name: "Distribution", exact: true}).click();
  await expect(page).toHaveURL(/summary_table=distribution/u);
  await page.goBack();
  await expect(page.getByRole("tab", {name: "Normalized forms", exact: true})).toHaveAttribute("aria-selected", "true");
  await page.getByRole("tab", {name: "Dataset builder", exact: true}).click();
  await page.getByRole("combobox", {name: "File type", exact: true}).selectOption("tsv");
  await expect(page).toHaveURL(/format=tsv/u);
  expect(new URL(page.url()).searchParams.get("summary_dialect")).toBe("Xiuguluan");
  await page.getByRole("tab", {name: "Linguistic summaries", exact: true}).click();
  await page.reload();
  await expect(page.locator(".summaries").getByRole("combobox", {name: "Dialect", exact: true})).toHaveValue("Xiuguluan");
  await page.locator(".summaries").getByRole("combobox", {name: "Language", exact: true}).selectOption("");
  await expect(page.locator(".summary-table")).toHaveCount(0);
});

test("dataset previews isolate and retry one XML-level failure", async ({page}) => {
  await disableServiceWorkerForRouting(page);
  const requests = {sentence: 0, word: 0, morpheme: 0};
  // Adding a level restarts the previews, so every request fails until the retry.
  let failWord = true;
  await page.route(/\/datasets\/preview\?/u, async (route) => {
    const level = new URL(route.request().url()).searchParams.get("record_level") as keyof typeof requests;
    requests[level] += 1;
    if (level === "word" && failWord) {
      await route.fulfill({
        status: 504,
        contentType: "application/json",
        body: JSON.stringify({
          error: {code: "query_timeout", message: "Dataset preview timed out"},
        }),
      });
      return;
    }
    await route.continue();
  });

  await page.goto("research");
  await page.getByRole("combobox", {name: "Formosan language", exact: true}).first().selectOption({label: "Amis"});
  await page.locator(".builder__level-options").getByText("Word", {exact: true}).click();
  await page.locator(".builder__level-options").getByText("Morpheme", {exact: true}).click();

  const previewTabs = page.locator(".builder__preview-tabs");
  await expect(previewTabs.getByRole("tab", {name: /Word/iu})).toContainText("Error");
  await previewTabs.getByRole("tab", {name: /Morpheme/iu}).click();
  await expect(page.locator(".builder__preview").getByRole("table")).toBeVisible();
  await previewTabs.getByRole("tab", {name: /Sentence/iu}).click();
  await expect(page.locator(".builder__preview").getByRole("table")).toBeVisible();
  await expect(page.getByRole("button", {name: "Download dataset"})).toBeDisabled();

  const beforeRetry = {...requests};
  failWord = false;
  await previewTabs.getByRole("tab", {name: /Word/iu}).click();
  await page.getByRole("button", {name: "Retry W preview"}).click();
  await expect(page.locator(".builder__preview").getByRole("table")).toBeVisible();
  await expect(page.getByRole("button", {name: "Download dataset"})).toBeEnabled();
  expect(requests.word).toBe(beforeRetry.word + 1);
  expect(requests.sentence).toBe(beforeRetry.sentence);
  expect(requests.morpheme).toBe(beforeRetry.morpheme);
});

test("developer routes expose the query contract and static metadata", async ({browserName, context, page}) => {
  await disableServiceWorkerForRouting(page);
  if (browserName === "chromium") {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  }
  await page.goto("developers");
  await expect(page.getByRole("heading", {name: "Live query API"})).toBeVisible();
  await expect(page.locator(".developer-services")).toContainText("available");
  await expect(page.getByRole("link", {name: "API reference", exact: true})).toHaveAttribute("href", /\/docs$/u);
  await expect(page.locator(".api-request-preview")).toContainText("translation_language");
  let releaseRequest = () => undefined;
  const requestGate = new Promise<void>((resolve) => { releaseRequest = resolve; });
  await page.route(/\/dictionary\?/u, async (route) => {
    await requestGate;
    await route.continue();
  });
  await page.getByRole("button", {name: "Run request"}).click();
  await expect(page.locator(".api-explorer__response .loading-state--code")).toContainText("Waiting for API response");
  releaseRequest();
  await expect(page.locator(".api-explorer__response")).toContainText('"headword": "lima"');
  await expect(page.locator(".api-explorer__response .code-token--property").first()).toBeVisible();
  await expect(page.locator(".api-explorer__response .code-token--string").first()).toBeVisible();
  await page.unroute(/\/dictionary\?/u);
  await page.getByRole("button", {name: "Sentences", exact: true}).click();
  await expect(page.getByRole("button", {name: "Sentences", exact: true})).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", {name: "Run request"}).click();
  await expect(page.locator(".api-explorer__response")).toContainText('"standard":');
  await expect(page.locator(".code-example")).toContainText("/concordance");
  await page.getByRole("tab", {name: "JavaScript"}).click();
  await expect(page.getByRole("tabpanel")).toContainText("URLSearchParams");
  const keywordColor = await page.locator(".code-example .code-token--keyword").first()
    .evaluate((element) => getComputedStyle(element).color);
  const stringColor = await page.locator(".code-example .code-token--string").first()
    .evaluate((element) => getComputedStyle(element).color);
  expect(keywordColor).not.toBe(stringColor);
  if (browserName === "chromium") {
    await page.getByRole("button", {name: "Copy code"}).click();
    await expect(page.getByRole("button", {name: "Copied"})).toBeVisible();
  }
  await page.getByRole("combobox", {name: "Search in"}).selectOption("translation");
  await expect(page.getByRole("textbox", {name: "Translation language tag"})).toHaveValue("eng");
  await expect(page.locator(".api-request-preview")).toContainText("translation_language");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await page.getByRole("button", {name: "Traditional Chinese"}).click();
  await expect(page.getByRole("heading", {name: "API 測試工具"})).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await page.setViewportSize({width: 320, height: 700});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  for (const block of await page.locator(".code-lines").all()) {
    const sizes = await block.evaluate((element) => ({
      client: element.clientWidth,
      scroll: element.scrollWidth,
    }));
    expect(sizes.scroll).toBeLessThanOrEqual(sizes.client + 1);
  }
  await expectAccessible(page);
});

test("static resources remain usable when the query service is unavailable", {tag: "@production-smoke"}, async ({page}) => {
  await disableServiceWorkerForRouting(page);
  await page.route("**/readyz", (route) =>
    route.fulfill({status: 503, contentType: "application/json", body: "{}"}),
  );
  await page.goto("");
  await expect(page.getByRole("heading", {level: 1})).toContainText("FormosanBank");
  await page.goto("lookup");
  await expect(page.getByText("Corpus search is temporarily unavailable.")).toBeVisible();
  await page.goto("downloads");
  await expect(page.getByRole("heading", {level: 1})).toHaveText("Download public data");
});

test("tool layouts reflow in both locales and respect reduced motion", async ({page}, testInfo) => {
  test.skip(testInfo.project.name !== "desktop-chromium", "Breakpoint matrix runs once; journeys cover each engine.");
  await page.emulateMedia({reducedMotion: "reduce"});
  for (const locale of ["en", "zh-Hant"]) {
    await page.goto("lookup");
    await page.getByRole("button", {name: locale === "en" ? "EN English" : "繁中 Traditional Chinese", exact: true}).click();
    for (const width of [320, 375, 768, 1280]) {
      await page.setViewportSize({width, height: 900});
      for (const route of [
        "", "lookup", "lookup?type=dictionary&q=lima&language=lang_amis", "learn", "research?language=lang_amis",
        "research?view=summaries&language=lang_amis", "developers", "downloads", "about", "docs", "explore",
        "models", "languages/lang_amis", "corpora/corpus_testcorpus",
      ]) {
        await page.goto(route);
        await page.evaluate(() => { document.documentElement.style.scrollbarGutter = "stable"; });
        await expect(page.getByRole("heading", {level: 1})).toBeVisible();
        await expect(page.locator("html")).toHaveAttribute("lang", locale);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `${locale} ${width} ${route}`).toBe(true);
        // Late content must not push a visible footer down, and small buttons must stay tappable.
        expect((await page.locator(".footer").boundingBox())?.y, `${width} ${route} footer`).toBeGreaterThanOrEqual(900);
        // A button with the browser's own border has no style, and neighbors must not touch.
        expect(await page.evaluate(() => {
          const shown = [...document.querySelectorAll<HTMLElement>("button, a.button")].filter((item) => item.offsetParent);
          return shown.filter((item) => {
            const next = item.nextElementSibling;
            const touches = item.classList.contains("button") && next?.classList.contains("button")
              && next.getBoundingClientRect().left - item.getBoundingClientRect().right < 4
              && next.getBoundingClientRect().top - item.getBoundingClientRect().bottom < 4;
            return getComputedStyle(item).borderStyle === "outset" || touches;
          }).map((item) => item.textContent);
        }), `${width} ${route} buttons`).toEqual([]);
        for (const button of await page.locator(".text-button:visible").all()) {
          expect((await button.boundingBox())?.height, `${width} ${route} button`).toBeGreaterThanOrEqual(24);
        }
      }
    }
  }
  // CSS zoom doubles control/text size while retaining the 1280px viewport.
  await page.goto("research?language=lang_amis");
  await page.evaluate(() => { document.documentElement.style.zoom = "2"; });
  await expect(page.getByRole("heading", {level: 1})).toBeVisible();
  const overflow = await page.evaluate(() => ({width: window.innerWidth, right: document.body.getBoundingClientRect().right}));
  expect(overflow.right).toBeLessThanOrEqual(overflow.width + 1);
  const motion = await page.locator(".builder").evaluate((element) => getComputedStyle(element).animationDuration);
  expect(Number.parseFloat(motion)).toBeLessThanOrEqual(0.00001);
});

test("prepared downloads list the curated formats", async ({page}) => {
  await page.goto("downloads");
  await expect(page.getByRole("heading", {name: "Nested sentence JSONL", exact: true})).toBeVisible();
  expect(await page.locator(".artifact-card").count()).toBeGreaterThanOrEqual(7);
  const nested = page.locator(".artifact-card").filter({has: page.getByRole("heading", {name: "Nested sentence JSONL", exact: true})});
  await expect(nested.getByRole("link", {name: "Download", exact: true})).toHaveAttribute("href", /\/hierarchical-jsonl\.zip$/u);
  await nested.getByText("Technical details", {exact: true}).click();
  await expect(nested).toContainText("SHA-256");
  await page.getByRole("button", {name: "Traditional Chinese"}).click();
  await expect(page.getByRole("heading", {name: "巢狀句子 JSONL", exact: true})).toBeVisible();
});

test("route navigation focuses content without hiding the heading", async ({page}) => {
  await page.goto("downloads");
  await page.getByRole("navigation", {name: "Footer", exact: true}).getByRole("link", {name: "Docs", exact: true}).click();
  await expect(page.getByRole("heading", {name: "Docs", exact: true})).toBeVisible();
  await expect(page.locator("main")).toBeFocused();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  const heading = await page.getByRole("heading", {name: "Docs", exact: true}).boundingBox();
  const navigation = await page.locator(".topbar").boundingBox();
  expect(heading && navigation && heading.y >= navigation.y + navigation.height).toBe(true);
});
