import {useCallback, useEffect, useMemo, useState, type ChangeEvent} from "react";

import {useI18n} from "../i18n";
import {Link} from "../routing";
import {
  cardsAsAnkiTsv,
  cardsAsCsv,
  clearCards,
  deckErrorMessage,
  deleteCard,
  exportBackup,
  listCards,
  restoreBackup,
  saveCard,
  scheduleCard,
  manualStudyCard,
  type Grade,
  type StudyCard,
} from "../study";
import {LoadingState} from "./LoadingState";

function download(value: string, name: string, type: string) {
  const url = URL.createObjectURL(new Blob([value], {type}));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  URL.revokeObjectURL(url);
}

export function StudyDeck({
  currentRelease,
  languageId,
  dialect,
}: {
  currentRelease: string;
  languageId: string;
  dialect: string;
}) {
  const {locale, number, t, tx} = useI18n();
  const [cards, setCards] = useState<StudyCard[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showAnswer, setShowAnswer] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const [filter, setFilter] = useState("");
  const [manualFront, setManualFront] = useState("");
  const [manualBack, setManualBack] = useState("");
  const [manualDeck, setManualDeck] = useState(() => tx("My cards", "我的字卡"));
  const [manualTags, setManualTags] = useState("");
  const [manualDirection, setManualDirection] = useState<StudyCard["direction"]>("recognition");
  const reload = useCallback(() => {
    listCards().then(
      (nextCards) => {
        setCards(nextCards);
        setNow(Date.now());
        setLoading(false);
      },
      (cause: unknown) => {
        setError(deckErrorMessage(cause, tx));
        setLoading(false);
      },
    );
  }, [tx]);

  useEffect(reload, [reload]);
  const due = useMemo(
    () =>
      [...cards]
        .filter((card) => Date.parse(card.dueAt) <= now)
        .sort((left, right) => left.dueAt.localeCompare(right.dueAt)),
    [cards, now],
  );
  const current = due[0];
  const dueTime = (value: string) =>
    new Intl.DateTimeFormat(locale, {dateStyle: "medium", timeStyle: "short"}).format(new Date(value));
  const nextDue = current ? undefined : cards.map((card) => card.dueAt).sort()[0];
  const queues = {
    new: cards.filter((card) => card.repetitions === 0 && card.lapses === 0).length,
    learning: cards.filter(
      (card) => card.intervalDays === 0 && (card.repetitions > 0 || card.lapses > 0),
    ).length,
    review: cards.filter((card) => card.intervalDays > 0).length,
  };
  const staleCards = cards.filter(
    (card) => card.source && card.source.releaseId !== currentRelease,
  );
  const visibleCards = cards.filter((card) => {
    const needle = filter.trim().toLocaleLowerCase();
    return (
      !needle ||
      `${card.front} ${card.back} ${card.deck} ${card.tags.join(" ")}`
        .toLocaleLowerCase()
        .includes(needle)
    );
  });

  async function grade(value: Grade) {
    if (!current) return;
    await perform(async () => {
      await saveCard(scheduleCard(current, value, new Date()));
      setShowAnswer(false);
      reload();
    });
  }

  async function perform(action: () => Promise<void>) {
    try {
      await action();
      setError("");
    } catch (cause) {
      setError(deckErrorMessage(cause, tx));
    }
  }

  async function backup() {
    await perform(async () => {
      const value = await exportBackup();
      download(
        `${JSON.stringify(value, null, 2)}\n`,
        `kakarayan-study-${new Date().toISOString().slice(0, 10)}.json`,
        "application/json",
      );
    });
  }

  async function restore(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setNotice("");
    try {
      if (file.size > 20 * 1024 * 1024) throw new Error(tx("Backup must be 20 MiB or smaller.", "備份不得超過 20 MiB。"));
      const {added, kept} = await restoreBackup(JSON.parse(await file.text()) as unknown);
      setError("");
      setNotice(tx(
        `Added ${number(added)} card${added === 1 ? "" : "s"} from the backup. ${number(kept)} already on this device ${kept === 1 ? "was" : "were"} kept unchanged.`,
        `已從備份新增 ${number(added)} 張卡片。此裝置上已有的 ${number(kept)} 張保持不變。`,
      ));
      reload();
    } catch (cause) {
      setError(`${deckErrorMessage(cause, tx)} ${tx("No cards from the file were restored.", "檔案中的卡片均未還原。")}`);
    }
  }

  async function remove(card: StudyCard) {
    if (!window.confirm(tx(`Delete "${card.front}" from this device?`, `要從此裝置刪除「${card.front}」嗎？`))) return;
    await perform(async () => {
      await deleteCard(card.id);
      reload();
    });
  }

  async function resetAll() {
    if (!window.confirm(tx("Delete every Kakarayan study card from this browser?", "要從此瀏覽器刪除所有 Kakarayan 學習卡片嗎？"))) return;
    await perform(async () => {
      await clearCards();
      reload();
    });
  }

  async function addManualCard() {
    try {
      await saveCard(manualStudyCard({
        front: manualFront,
        back: manualBack,
        languageId,
        deck: manualDeck,
        tags: [dialect, ...manualTags.split(/[,\n]/u)].filter(Boolean),
        direction: manualDirection,
      }));
      setManualFront("");
      setManualBack("");
      setManualTags("");
      setError("");
      reload();
    } catch (cause) {
      setError(deckErrorMessage(cause, tx));
    }
  }

  if (loading) {
    return (
      <LoadingState
        className="study-deck"
        kind="results"
        label={tx("Loading study deck", "正在載入學習字卡")}
      />
    );
  }

  return (
    <section className="study-deck">
      <div className="deck-toolbar">
        <div>
          <strong>{number(cards.length)}</strong> {tx(cards.length === 1 ? "card" : "cards", "張卡片")} ·{" "}
          <strong>{number(due.length)}</strong> {t("deck.due")}
        </div>
        {cards.length > 0 && (
          <dl className="queue-summary">
            <div><dt>{tx("New", "新卡")}</dt><dd>{number(queues.new)}</dd></div>
            <div><dt>{tx("Learning", "學習中")}</dt><dd>{number(queues.learning)}</dd></div>
            <div><dt>{tx("Review", "複習")}</dt><dd>{number(queues.review)}</dd></div>
          </dl>
        )}
      </div>
      {error && <p className="callout callout--error">{error}</p>}
      {notice && <p className="callout callout--info" role="status">{notice}</p>}
      {!cards.length && <div className="empty-state">{t("deck.empty")}</div>}
      {nextDue && (
        <div className="empty-state" role="status">
          {tx(`Nothing is due. The next card is due ${dueTime(nextDue)}.`, `目前沒有到期的卡片。下一張卡片於 ${dueTime(nextDue)} 到期。`)}
        </div>
      )}
      {current && (
        <article className="review-card">
          <span>{current.deck}{current.restoredAt && <> · {tx("restored card", "還原的卡片")}</>}</span>
          <h2>{current.direction === "production" ? current.back : current.front}</h2>
          {!showAnswer ? (
            <button className="button button--primary" onClick={() => setShowAnswer(true)}>
              {tx("Show answer", "顯示答案")}
            </button>
          ) : (
            <>
              <div className="review-answer">
                {current.direction === "production" ? current.front : current.back}
              </div>
              <div className="grade-row" aria-label={tx("Review grade", "複習評分")}>
                {(["again", "hard", "good", "easy"] as Grade[]).map((gradeValue) => (
                  <button key={gradeValue} onClick={() => grade(gradeValue)}>
                    {{
                      again: tx("Again", "重來"),
                      hard: tx("Hard", "困難"),
                      good: tx("Good", "良好"),
                      easy: tx("Easy", "簡單"),
                    }[gradeValue]}
                  </button>
                ))}
              </div>
            </>
          )}
          {current.source && showAnswer && (
            <small>
              {current.restoredAt
                ? <>{tx("Unverified source from a backup file:", "來自備份檔、未經驗證的來源：")} {current.source.recordId}</>
                : <Link to={`/lookup?${new URLSearchParams({type: "sentences", record: current.source.recordId})}`}>{tx("Open the source sentence", "開啟來源例句")}</Link>}
              {" · "}{tx("release", "資料版本")} {current.source.releaseId}
            </small>
          )}
          {current.audioReferences.length > 0 && (
            <small>{number(current.audioReferences.length)} {tx("source audio reference(s) retained", "筆來源音訊參照已保留")}</small>
          )}
        </article>
      )}
      <details className="manual-card">
        <summary>{tx("Create a card", "建立卡片")}</summary>
        <div className="manual-card__form">
          <label className="field">
            {tx("Prompt", "提示")}
            <textarea rows={3} value={manualFront} onChange={(event) => setManualFront(event.target.value)} />
          </label>
          <label className="field">
            {tx("Answer", "答案")}
            <textarea rows={3} value={manualBack} onChange={(event) => setManualBack(event.target.value)} />
          </label>
          <label className="field">
            {tx("Deck", "牌組")}
            <input value={manualDeck} onChange={(event) => setManualDeck(event.target.value)} />
          </label>
          <label className="field">
            {tx("Direction", "方向")}
            <select value={manualDirection} onChange={(event) => setManualDirection(event.target.value as StudyCard["direction"])}>
              <option value="recognition">{tx("Formosan → meaning", "南島語 → 釋義")}</option>
              <option value="production">{tx("Meaning → Formosan", "釋義 → 南島語")}</option>
            </select>
          </label>
          <label className="field">
            {tx("Tags, comma separated", "標籤，以逗號分隔")}
            <input value={manualTags} onChange={(event) => setManualTags(event.target.value)} />
          </label>
          <button className="button button--primary" disabled={!manualFront.trim() || !manualBack.trim()} onClick={addManualCard}>
            {tx("Add to local deck", "加入本機牌組")}
          </button>
        </div>
      </details>
      {cards.length > 0 && (
        <details className="card-inventory">
          <summary>{tx("All local cards", "所有本機卡片")} ({number(cards.length)})</summary>
          {staleCards.length > 0 && (
            <p>{tx(
              `${staleCards.length} saved from an older data release. Open the source to see the current text.`,
              `${number(staleCards.length)} 張儲存自較舊的資料版本。開啟來源可查看目前的文字。`,
            )}</p>
          )}
          <label className="field">
            {tx("Filter cards, decks, or tags", "篩選卡片、牌組或標籤")}
            <input value={filter} onChange={(event) => setFilter(event.target.value)} />
          </label>
          <ul>
            {visibleCards.map((card) => (
              <li key={card.id}>
                <span>
                  <strong>{card.front}</strong>
                  {card.back}
                  <small>{card.deck} · {card.tags.join(" · ") || tx("no tags", "無標籤")}</small>
                </span>
                <button className="text-button text-button--danger" onClick={() => remove(card)}>
                  {tx("Delete", "刪除")}
                </button>
              </li>
            ))}
          </ul>
          <button className="button button--danger" onClick={resetAll}>
            {tx("Delete all local cards", "刪除所有本機卡片")}
          </button>
        </details>
      )}
      <div className="button-row deck-files">
        <button className="button button--quiet" onClick={backup} disabled={!cards.length}>
          {t("deck.export")}
        </button>
        <button
          className="button button--quiet"
          onClick={() =>
            download(cardsAsAnkiTsv(cards), "kakarayan-anki.tsv", "text/tab-separated-values")
          }
          disabled={!cards.length}
        >
          Anki TSV
        </button>
        <button
          className="button button--quiet"
          onClick={() =>
            download(cardsAsCsv(cards), "kakarayan-study.csv", "text/csv;charset=utf-8")
          }
          disabled={!cards.length}
        >
          CSV
        </button>
        <label className="button button--quiet file-button">
          {t("deck.import")}
          <input type="file" accept="application/json,.json" onChange={restore} />
        </label>
      </div>
    </section>
  );
}
