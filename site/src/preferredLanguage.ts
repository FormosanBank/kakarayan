import type {AppData} from "./types";

const STORAGE_KEY = "kakarayan-language";

/** Use the language in the link, then the one chosen last on this device, then Amis. */
export function startingLanguage(data: AppData, requested: string | null): string {
  let remembered: string | null = null;
  try { remembered = window.localStorage.getItem(STORAGE_KEY); } catch { /* Storage can be blocked. */ }
  const known = (match: (language: AppData["languages"][number]) => boolean) => data.languages.find(match)?.id;
  return known((item) => item.id === requested) ?? known((item) => item.id === remembered)
    ?? known((item) => item.name === "Amis") ?? data.languages[0]?.id ?? "";
}

export function rememberLanguage(id: string): void {
  try { window.localStorage.setItem(STORAGE_KEY, id); } catch { /* The choice still applies to this page. */ }
}
