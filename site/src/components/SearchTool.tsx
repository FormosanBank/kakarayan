import {useCallback, useEffect, useId, useMemo, useRef, useState, type FormEvent, type RefObject} from "react";

import {concordance, dictionary} from "../apiClient";
import {apiErrorMessage, isAbortError} from "../apiErrors";
import {useI18n} from "../i18n";
import {rememberLanguage, startingLanguage} from "../preferredLanguage";
import {useSearchParams} from "../routing";
import {cardFromDictionaryEntry, cardFromRecord, deckErrorMessage, saveCard} from "../study";
import {availableTranslation, translationCounts, translationLanguageName} from "../translationLanguages";
import type {
  AppData,
  DictionaryEntry,
  MatchMode,
  SearchDirection,
  SearchRecord,
  SentenceSummary,
  TierRequirement,
} from "../types";
import {CandidateGroups} from "./CandidateGroups";
import {Diagnostics} from "./Diagnostics";
import {LetterKeys} from "./LetterKeys";
import {LoadingState} from "./LoadingState";
import {LinkedRecord, SearchResultCard} from "./SearchResultCard";

export type LookupKind = "dictionary" | "sentences";
// Matches the query box limit, so a shared link cannot preload a longer query.
const MAX_QUERY_LENGTH = 2048;
const MATCH_MODES: MatchMode[] = ["exact", "prefix", "contains"];
const REQUIREMENTS: TierRequirement[] = [
  "translation",
  "audio",
  "phonology",
  "interlinear",
  "unclear",
];

function scopeKey(params: URLSearchParams): string {
  return JSON.stringify(["type", "q", "language", "corpus", "dialect", "direction", "target", "mode", "require"]
    .map((key) => [key, params.getAll(key)]));
}

export function SearchTool({
  data,
  kind,
  draftRef,
  learner = false,
  selectedLanguageId,
  selectedDialect,
  onPractice,
  onViewSentences,
}: {
  data: AppData;
  kind: LookupKind;
  learner?: boolean;
  /** Holds the typed query, so switching lookup type does not lose it. */
  draftRef: RefObject<string>;
  selectedLanguageId?: string;
  selectedDialect?: string;
  onPractice?: (record: SearchRecord, targetLanguage: string) => void;
  onViewSentences?: (entry: DictionaryEntry) => void;
}) {
  const {dialectName, languageName, locale, number, t, tx} = useI18n();
  const [params, setParams] = useSearchParams();
  const radioName = useId();
  const queryInput = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState((params.get("q") ?? "").slice(0, MAX_QUERY_LENGTH));
  const [languageId, setLanguageId] = useState(selectedLanguageId ?? startingLanguage(data, params.get("language")));
  const [corpusId, setCorpusId] = useState(data.corpora.find((item) => item.id === params.get("corpus") && item.languages.includes(languageId))?.id ?? "");
  const [dialect, setDialect] = useState(selectedDialect ?? data.languages.find((item) => item.id === languageId)?.dialects.find((value) => value === params.get("dialect")) ?? "");
  const [chosenDirection, setDirection] = useState<SearchDirection>(
    params.get("direction") === "translation" ? "translation" : "formosan",
  );
  const requestedMode = params.get("mode");
  const [match, setMatch] = useState<MatchMode>(
    MATCH_MODES.find((mode) => mode === requestedMode) ?? (kind === "sentences" ? "contains" : "exact"),
  );
  const [requirements, setRequirements] = useState<TierRequirement[]>(
    REQUIREMENTS.filter((value) => params.getAll("require").includes(value)),
  );
  const [chosenTranslation, setTranslationLanguage] = useState(params.get("target") ?? "eng");
  const translations = useMemo(() => translationCounts(data, languageId, corpusId), [data, languageId, corpusId]);
  const targets = Object.keys(translations);
  const translationLanguage = useMemo(
    () => availableTranslation(translations, chosenTranslation, locale), [translations, chosenTranslation, locale],
  );
  const direction = targets.length ? chosenDirection : "formosan";
  const [dictionaryEntries, setDictionaryEntries] = useState<DictionaryEntry[]>([]);
  const [sentences, setSentences] = useState<SentenceSummary[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [searched, setSearched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loadingMode, setLoadingMode] = useState<"replace" | "append" | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const controller = useRef<AbortController | null>(null);
  // A link, a reload, and browser history all show their results without another click.
  const urlSearchRef = useRef(Boolean(params.get("q")));
  const acceptedParams = useRef(scopeKey(params));
  const seenParams = useRef(params);

  const selectedLanguage = data.languages.find((language) => language.id === languageId);
  const selectedTranslationLanguage = translationLanguageName(translationLanguage, locale);
  const linkedRecord = kind === "sentences" ? params.get("record") : null;
  const canSearch = Boolean(query.trim() && languageId && !data.query.error);
  const searchLanguageValue = direction === "formosan"
    ? "formosan"
    : `translation:${translationLanguage}`;
  const queryLabel = direction === "formosan"
    ? (kind === "dictionary"
        ? tx(
            `${selectedLanguage ? languageName(selectedLanguage) : "Formosan"} word`,
            `${selectedLanguage ? languageName(selectedLanguage) : "臺灣南島語"}單詞`,
          )
        : tx(
            `${selectedLanguage ? languageName(selectedLanguage) : "Formosan"} word or phrase`,
            `${selectedLanguage ? languageName(selectedLanguage) : "臺灣南島語"}單詞或片語`,
          ))
    : (kind === "dictionary"
        ? tx(`${selectedTranslationLanguage} word or meaning`, `${selectedTranslationLanguage}單詞或釋義`)
        : tx(`${selectedTranslationLanguage} word or phrase`, `${selectedTranslationLanguage}單詞或片語`));
  const relevantCorpora = useMemo(
    () => data.corpora.filter((corpus) => corpus.languages.includes(languageId)),
    [data.corpora, languageId],
  );

  const resetResults = useCallback(() => {
    controller.current?.abort();
    controller.current = null;
    urlSearchRef.current = false;
    setDictionaryEntries([]);
    setSentences([]);
    setCursor(null);
    setSearched(false);
    setBusy(false);
    setLoadingMode(null);
    setError("");
    setNotice("");
  }, [setNotice]);

  useEffect(() => {
    // Refreshed site data also runs this effect, sometimes just before a finished search updates
    // the address. Only a changed address is a navigation.
    if (seenParams.current === params) return;
    seenParams.current = params;
    const encoded = scopeKey(params);
    if (acceptedParams.current === encoded) return;
    acceptedParams.current = encoded;
    resetResults();
    const id = selectedLanguageId ?? startingLanguage(data, params.get("language"));
    const language = data.languages.find((item) => item.id === id);
    setLanguageId(id);
    setCorpusId(data.corpora.find((item) => item.id === params.get("corpus") && item.languages.includes(id))?.id ?? "");
    setDialect(selectedDialect ?? language?.dialects.find((value) => value === params.get("dialect")) ?? "");
    setQuery((params.get("q") ?? "").slice(0, MAX_QUERY_LENGTH));
    setDirection(params.get("direction") === "translation" ? "translation" : "formosan");
    setTranslationLanguage(params.get("target") ?? "eng");
    setMatch(MATCH_MODES.find((value) => value === params.get("mode")) ?? (kind === "sentences" ? "contains" : "exact"));
    setRequirements(REQUIREMENTS.filter((value) => params.getAll("require").includes(value)));
    urlSearchRef.current = Boolean(params.get("q"));
  }, [params, data, kind, selectedLanguageId, selectedDialect, resetResults]);

  useEffect(() => () => controller.current?.abort(), []);

  const run = useCallback(
    async (append: boolean, fromUrl = false) => {
      if (!canSearch) return;
      controller.current?.abort();
      const next = new AbortController();
      controller.current = next;
      setBusy(true);
      setLoadingMode(append ? "append" : "replace");
      setError("");
      if (!append) {
        setDictionaryEntries([]);
        setSentences([]);
        setCursor(null);
        setSearched(false);
      }
      try {
        const options = {
          q: query.trim(),
          languageId,
          corpusId,
          dialect,
          direction,
          translationLanguage,
          match,
          requirements: kind === "sentences" ? requirements : [],
          limit: 25,
          cursor: append ? cursor : null,
        };
        if (kind === "dictionary") {
          const result = await dictionary(data.meta.release_id, options, next.signal);
          if (next.signal.aborted || controller.current !== next) return;
          setDictionaryEntries((current) => append ? [...current, ...result.items] : result.items);
          setCursor(result.next_cursor);
        } else {
          const result = await concordance(data.meta.release_id, options, next.signal);
          if (next.signal.aborted || controller.current !== next) return;
          setSentences((current) => append ? [...current, ...result.items] : result.items);
          setCursor(result.next_cursor);
        }
        setSearched(true);
        if (!append) {
          const nextParams = new URLSearchParams({
            ...(learner && {tool: "lookup"}),
            type: kind,
            q: query.trim(),
            language: languageId,
            direction,
            mode: match,
            ...(translationLanguage && {target: translationLanguage}),
            ...(corpusId && {corpus: corpusId}),
            ...(dialect && {dialect}),
          });
          for (const requirement of requirements) nextParams.append("require", requirement);
          if (fromUrl && linkedRecord) nextParams.set("record", linkedRecord);
          acceptedParams.current = scopeKey(nextParams);
          setParams(nextParams, {replace: fromUrl});
        }
      } catch (cause) {
        if (!isAbortError(cause)) {
          setError(apiErrorMessage(cause, tx));
        }
      } finally {
        if (controller.current === next) {
          setBusy(false);
          setLoadingMode(null);
        }
      }
    },
    [
      canSearch, corpusId, cursor, data.meta.release_id, dialect, direction, kind, languageId,
      match, query, requirements, setParams, translationLanguage, learner, linkedRecord, tx,
    ],
  );

  useEffect(() => {
    if (!urlSearchRef.current || !canSearch) return;
    const timer = window.setTimeout(() => {
      urlSearchRef.current = false;
      void run(false, true);
    });
    return () => window.clearTimeout(timer);
  }, [canSearch, run]);
  useEffect(() => { draftRef.current = query; }, [draftRef, query]);

  function submit(event: FormEvent) {
    event.preventDefault();
    void run(false);
  }

  function changeSearchLanguage(value: string) {
    resetResults();
    setQuery("");
    if (value === "formosan") {
      setDirection("formosan");
      return;
    }
    const target = value.replace(/^translation:/u, "");
    setTranslationLanguage(target);
    setDirection("translation");
  }

  function searchContaining(inDirection: SearchDirection) {
    const next = new URLSearchParams(params);
    next.set("direction", inDirection);
    next.set("mode", "contains");
    setParams(next);
  }

  async function saveDictionary(entry: DictionaryEntry) {
    try {
      await saveCard(
        cardFromDictionaryEntry(entry, data.meta.release_id, translationLanguage),
      );
      setNotice(tx(`${entry.display_form} saved.`, `已儲存「${entry.display_form}」。`));
    } catch (cause) {
      setNotice(deckErrorMessage(cause, tx));
    }
  }

  async function saveSentence(record: SearchRecord) {
    try {
      await saveCard(cardFromRecord(record, data.meta.release_id, translationLanguage));
      setNotice(tx("Sentence saved.", "已儲存句子。"));
    } catch (cause) {
      setNotice(deckErrorMessage(cause, tx));
    }
  }

  const resultCount = kind === "dictionary" ? dictionaryEntries.length : sentences.length;
  const replacingResults = busy && loadingMode === "replace";
  return (
    <section className={`search-tool search-tool--${kind} ${learner ? "search-tool--learner" : ""}`}>
      {data.query.error && (
        <div className="callout callout--error">
          <p>{tx("Corpus search is temporarily unavailable.", "語料搜尋暫時無法使用。")}</p>
          <Diagnostics meta={data.meta} imageCommit={data.query.imageCommit ?? null} error={new Error(data.query.error)} />
        </div>
      )}
      <form className="search-form" onSubmit={submit}>
        <div className={`search-form__fields ${selectedLanguageId ? "search-form__fields--controlled" : ""}`}>
          {!selectedLanguageId && (
            <label className="field search-form__formosan-language">
              {tx("Formosan language", "臺灣南島語")}
              <select value={languageId} onChange={(event) => {
                if (event.target.value === languageId) return;
                resetResults();
                rememberLanguage(event.target.value);
                setLanguageId(event.target.value);
                setCorpusId("");
                setDialect("");
              }}>
                {data.languages.map((language) => <option key={language.id} value={language.id}>{languageName(language)}</option>)}
              </select>
            </label>
          )}
          <label className="field search-form__search-language">
            {tx("Search text language", "搜尋文字語言")}
            <select
              value={searchLanguageValue}
              onChange={(event) => changeSearchLanguage(event.target.value)}
            >
              <option value="formosan">
                {selectedLanguage ? languageName(selectedLanguage) : tx("Formosan", "臺灣南島語")}
              </option>
              {targets.map((target) => (
                <option key={target} value={`translation:${target}`}>
                  {translationLanguageName(target, locale)}
                </option>
              ))}
            </select>
          </label>
          {direction === "formosan" && (
            <label className="field search-form__result-language">
              {tx("Translations in", "翻譯語言")}
              <select
                disabled={targets.length === 0}
                value={translationLanguage}
                onChange={(event) => {
                  resetResults();
                  setTranslationLanguage(event.target.value);
                }}
              >
                {targets.length === 0 && <option value="">{tx("No translation", "沒有翻譯")}</option>}
                {targets.map((target) => (
                  <option key={target} value={target}>
                    {translationLanguageName(target, locale)}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div
            className={`field field--query search-form__query ${direction === "translation" ? "search-form__query--wide" : ""}`}
          >
            <div className="field__heading">
              <label htmlFor={`query-${kind}`}>{queryLabel}</label>
              {direction === "formosan" && <LetterKeys languageId={languageId} input={queryInput} />}
            </div>
            <input id={`query-${kind}`} value={query} maxLength={MAX_QUERY_LENGTH} onChange={(event) => {
              resetResults();
              setQuery(event.target.value);
            }} ref={queryInput} autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false} />
          </div>
          <div className="search-form__actions">
            <button className="button button--primary" disabled={busy || !canSearch}>
              {busy ? tx("Searching…", "搜尋中…") : t("search.submit")}
            </button>
          </div>
        </div>
        <details className="lookup-options">
          <summary>{tx("Search options", "搜尋選項")}</summary>
          <div className="lookup-options__grid">
            <div className="search-scope-note">
              <strong>{tx("Search fields", "搜尋欄位")}</strong>
              <span>{direction === "formosan"
                ? kind === "dictionary"
                  ? tx("Standard; original fallback; W / M forms", "標準形式；原始形式備用；W / M 形式")
                  : tx("Original + standard + alternate · S / W / M", "原始 + 標準 + 替代 · S / W / M")
                : tx(`${selectedTranslationLanguage} translations · S / W / M`, `${selectedTranslationLanguage}翻譯 · S / W / M`)}</span>
            </div>
            <label className="field">
              {tx("Corpus", "語料庫")}
              <select value={corpusId} onChange={(event) => {
                if (event.target.value === corpusId) return;
                resetResults();
                setCorpusId(event.target.value);
              }}>
                <option value="">{tx("All corpora", "所有語料庫")}</option>
                {relevantCorpora.map((corpus) => <option key={corpus.id} value={corpus.id}>{corpus.name}</option>)}
              </select>
            </label>
            <fieldset className="mode-picker">
              <legend>{tx("Match", "比對方式")}</legend>
              {MATCH_MODES.map((value) => <label key={value}><input type="radio" name={radioName} checked={match === value} onChange={() => {
                resetResults();
                setMatch(value);
              }} /><span>{t(`search.${value}`)}</span></label>)}
            </fieldset>
            {selectedDialect === undefined && selectedLanguage?.dialects.length ? (
              <label className="field">
                {tx("Dialect", "方言")}
                <select value={dialect} onChange={(event) => {
                  resetResults();
                  setDialect(event.target.value);
                }}>
                  <option value="">{tx("All dialects", "所有方言")}</option>
                  {selectedLanguage.dialects.map((value) => (
                    <option key={value} value={value}>{dialectName(value)}</option>
                  ))}
                </select>
              </label>
            ) : null}
            {kind === "sentences" && (
              <fieldset className="filter-checks">
                <legend>{tx("Require tiers", "必須包含")}</legend>
                {REQUIREMENTS.map((value) => (
                  <label key={value}>
                    <input
                      type="checkbox"
                      checked={requirements.includes(value)}
                      onChange={() => {
                        resetResults();
                        setRequirements((current) => current.includes(value)
                          ? current.filter((item) => item !== value)
                          : [...current, value]);
                      }}
                    />
                    <span>{tx(value, {
                      translation: "翻譯",
                      audio: "音訊",
                      phonology: "音韻",
                      interlinear: "逐行分析",
                      unclear: "不確定標註",
                    }[value])}</span>
                  </label>
                ))}
              </fieldset>
            )}
          </div>
        </details>
      </form>

      <div className="search-feedback" aria-live="polite">
        {error && (
          <div className="callout callout--error callout--action">
            <span>{error}</span>
            <button className="text-button" type="button" onClick={() => void run(false)}>
              {tx("Try again", "重試")}
            </button>
          </div>
        )}
        {busy && (
          <button
            className="text-button search-feedback__cancel"
            type="button"
            onClick={() => controller.current?.abort()}
          >
            {tx("Cancel", "取消")}
          </button>
        )}
        {searched && !error && !replacingResults && <p className="result-count">{number(resultCount)} {tx("shown", "筆顯示")}</p>}
      </div>
      {notice && <p className="search-notice" role="status">{notice}</p>}
      {!busy && searched && resultCount === 0 && <div className="empty-state">
        <p>{t("search.noResults")}</p>
        <div className="button-row">
          {match !== "contains" && (
            <button className="button button--quiet" type="button" onClick={() => searchContaining(direction)}>
              {tx(`Search for anything containing “${query.trim()}”`, `搜尋包含「${query.trim()}」的內容`)}
            </button>
          )}
          {direction === "formosan" && translationLanguage && (
            <button className="button button--quiet" type="button" onClick={() => searchContaining("translation")}>
              {tx(`Search ${selectedTranslationLanguage} translations for “${query.trim()}”`, `在${selectedTranslationLanguage}翻譯中搜尋「${query.trim()}」`)}
            </button>
          )}
        </div>
      </div>}

      {linkedRecord && !data.query.error && (
        <LinkedRecord
          id={linkedRecord}
          data={data}
          query={query}
          mode={match}
          direction={direction}
          targetLanguage={translationLanguage}
          learner={learner}
          onSave={(record) => void saveSentence(record)}
          onNotice={setNotice}
        />
      )}
      {replacingResults ? (
        <LoadingState
          kind="results"
          label={tx("Searching the corpus", "正在搜尋語料庫")}
        />
      ) : kind === "dictionary" ? (
        <CandidateGroups
          data={data}
          entries={dictionaryEntries}
          targetLanguage={translationLanguage}
          corpusId={corpusId}
          query={query}
          mode={match}
          direction={direction}
          onSave={(entry) => void saveDictionary(entry)}
          {...(onViewSentences && {onViewSentences})}
        />
      ) : (
        <div className="result-list">
          {sentences.map((summary) => (
            <SearchResultCard
              data={data}
              key={summary.id}
              summary={summary}
              query={query}
              mode={match}
              direction={direction}
              targetLanguage={translationLanguage}
              learner={learner}
              onSave={(record) => void saveSentence(record)}
              onNotice={setNotice}
              {...(onPractice
                ? {
                    onPractice: (record: SearchRecord) =>
                      onPractice(record, translationLanguage),
                  }
                : {})}
            />
          ))}
        </div>
      )}
      {loadingMode === "append" && (
        <LoadingState compact label={tx("Loading more results", "正在載入更多結果")} />
      )}
      {cursor && loadingMode !== "append" && <div className="pagination-actions"><button className="button button--quiet" disabled={busy} onClick={() => void run(true)}>{tx("Load more", "載入更多")}</button></div>}
    </section>
  );
}
