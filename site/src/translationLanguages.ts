import type {Locale} from "./i18n";
import type {AppData, TranslationCounts} from "./types";

const names: Record<string, [string, string]> = {
  cmn: ["Mandarin Chinese", "華語"],
  deu: ["German", "德文"],
  dru: ["Rukai", "魯凱語"],
  eng: ["English", "英文"],
  fra: ["French", "法文"],
  ita: ["Italian", "義大利文"],
  jpn: ["Japanese", "日文"],
  kor: ["Korean", "韓文"],
  lat: ["Latin", "拉丁文"],
  nld: ["Dutch", "荷蘭文"],
  por: ["Portuguese", "葡萄牙文"],
  pwn: ["Paiwan", "排灣語"],
  pyu: ["Puyuma", "卑南語"],
  spa: ["Spanish", "西班牙文"],
  zho: ["Chinese", "中文"],
  zxx: ["No language", "非語言內容"],
};

export function translationLanguageName(xmlLang: string, locale: Locale): string {
  const values = names[xmlLang.toLocaleLowerCase()];
  return values?.[locale === "zh-Hant" ? 1 : 0] ?? xmlLang.toLocaleUpperCase();
}

/** Keep the translations in the chosen language or, when there are none, all of them. */
export function preferredTranslations<T extends {xml_lang: string}>(items: readonly T[], chosen: string): T[] {
  const preferred = items.filter((item) => item.xml_lang === chosen);
  return preferred.length ? preferred : [...items];
}

/** Count translated sentences by language in one Formosan language and optional corpus. */
export function translationCounts(data: AppData, languageId: string, corpusId: string): TranslationCounts {
  return (corpusId
    ? data.corpora.find((corpus) => corpus.id === corpusId)?.translation_languages[languageId]
    : data.languages.find((language) => language.id === languageId)?.translation_languages) ?? {};
}

/** Keep the chosen translation language when the scope has it, or use the closest default. */
export function availableTranslation(counts: TranslationCounts, chosen: string, locale: Locale): string {
  if (chosen in counts) return chosen;
  const preferred = locale === "zh-Hant" ? "zho" : "eng";
  return preferred in counts ? preferred : Object.keys(counts)[0] ?? "";
}
