import {useI18n} from "../i18n";
import {Link} from "../routing";
import {translationLanguageName} from "../translationLanguages";
import type {AppData, DictionaryEntry, MatchMode, SearchDirection} from "../types";
import {QueryHighlight} from "./QueryHighlight";

// Common words occur in dozens of corpora. A few links fit; more open on request.
const INLINE_CORPORA = 3;

function EntryCorpora({data, ids}: {data: AppData; ids: string[]}) {
  const {number, tx} = useI18n();
  const links = ids.map((id) => (
    <Link key={id} to={`/corpora/${id}`}>{data.corpora.find((corpus) => corpus.id === id)?.name ?? id}</Link>
  ));
  if (ids.length <= INLINE_CORPORA) return <div className="dictionary-entry__corpora">{links}</div>;
  return (
    <details className="dictionary-entry__corpora">
      <summary>{tx(`${number(ids.length)} corpora`, `${number(ids.length)} 個語料庫`)}</summary>
      <div>{links}</div>
    </details>
  );
}

export function CandidateGroups({
  data,
  entries,
  targetLanguage,
  corpusId,
  query,
  mode,
  direction,
  onSave,
  onViewSentences,
}: {
  data: AppData;
  entries: DictionaryEntry[];
  targetLanguage: string;
  corpusId: string;
  query: string;
  mode: MatchMode;
  direction: SearchDirection;
  onSave: (entry: DictionaryEntry) => void;
  onViewSentences?: (entry: DictionaryEntry) => void;
}) {
  const {locale, number, tx} = useI18n();
  return (
    <div className="candidate-groups">
      {entries.map((entry) => {
        const sentenceLink = `/lookup?type=sentences&q=${encodeURIComponent(entry.headword)}&language=${encodeURIComponent(entry.language_id)}&direction=formosan&mode=exact${targetLanguage ? `&target=${encodeURIComponent(targetLanguage)}` : ""}${corpusId ? `&corpus=${encodeURIComponent(corpusId)}` : ""}`;
        const meanings = entry.meanings;
        // Spellings of one headword differ in case or in affix marks. Only the marks matter here.
        const otherSpellings = entry.variants.filter(
          (spelling) => spelling.toLocaleLowerCase() !== entry.display_form.toLocaleLowerCase(),
        );
        // An entry without the chosen language shows its other meanings, named by their language.
        const meaningLanguages = new Set(meanings.map((meaning) => meaning.xml_lang));
        const [onlyLanguage] = meaningLanguages.size === 1 ? meaningLanguages : [];
        return (
          <article key={entry.id} className="dictionary-entry">
            <header>
              <h2>
                <QueryHighlight
                  text={entry.display_form}
                  query={query}
                  mode={mode}
                  active={direction === "formosan"}
                />
                {entry.pronunciations.length > 0 && (
                  <small aria-label={tx("Pronunciation", "發音")}>{entry.pronunciations.slice(0, 3).join(" · ")}</small>
                )}
              </h2>
              <span>
                {number(entry.occurrences)} {tx(entry.occurrences === 1 ? "occurrence" : "occurrences", "筆出現")}
              </span>
            </header>
            <div className="dictionary-entry__meaning">
              <span>
                {onlyLanguage ? translationLanguageName(onlyLanguage, locale) : tx("Meanings", "釋義")}
              </span>
              {meanings.length ? (
                <ol>
                  {meanings.map((meaning) => (
                    <li key={`${meaning.xml_lang}:${meaning.text}`}>
                      {!onlyLanguage && (
                        <small>{translationLanguageName(meaning.xml_lang, locale)}</small>
                      )}
                      <QueryHighlight
                        text={meaning.text}
                        query={query}
                        mode={mode}
                        active={direction === "translation"}
                      />
                    </li>
                  ))}
                </ol>
              ) : (
                <p>{tx("No tagged word-level meaning.", "沒有已標記的詞級釋義。")}</p>
              )}
            </div>
            {otherSpellings.length > 0 && (
              <p className="dictionary-entry__spellings">
                <span>{tx("Also written", "其他寫法")}</span>
                <span>{otherSpellings.join(" · ")}</span>
              </p>
            )}
            <footer>
              {onViewSentences ? (
                <button
                  className="button button--quiet"
                  type="button"
                  onClick={() => onViewSentences(entry)}
                >
                  {tx("View sentences", "查看例句")}
                </button>
              ) : (
                <Link className="button button--quiet" to={sentenceLink}>
                  {tx("View sentences", "查看例句")}
                </Link>
              )}
              <button
                className="button button--primary"
                disabled={!entry.meanings.length}
                onClick={() => onSave(entry)}
              >
                {tx("Save word", "儲存單詞")}
              </button>
              <EntryCorpora data={data} ids={entry.corpus_ids} />
            </footer>
          </article>
        );
      })}
    </div>
  );
}
