import type {MessageKey} from "./i18nMessages";

interface PageInfo {
  title: MessageKey;
  description?: MessageKey;
}

/** Every fixed page. The app and the build's static copies take their titles from here. */
const pages = {
  "/": {title: "home.title"},
  "/lookup": {title: "lookup.title", description: "lookup.lede"},
  "/learn": {title: "learn.title", description: "learn.lede"},
  "/explore": {title: "explore.title", description: "explore.lede"},
  "/research": {title: "research.title"},
  "/downloads": {title: "download.title", description: "download.lede"},
  "/developers": {title: "developers.title"},
  "/docs": {title: "docs.title", description: "docs.lede"},
  "/models": {title: "models.title", description: "models.lede"},
  "/about": {title: "about.title", description: "about.lede"},
} satisfies Record<string, PageInfo>;

export type PagePath = keyof typeof pages;
export const pageInfo: Record<PagePath, PageInfo> = pages;

export function isPagePath(path: string): path is PagePath {
  return Object.hasOwn(pages, path);
}

export function pageDescription(path: PagePath): MessageKey {
  return pageInfo[path].description ?? "site.summary";
}

/** Search result addresses are endless, so search engines index the other pages instead. */
export function robotsPolicy(path: string): string {
  return `${path === "/lookup" ? "noindex" : "index"},follow,noai,noimageai`;
}
