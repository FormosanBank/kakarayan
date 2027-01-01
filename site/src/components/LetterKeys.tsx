import type {RefObject} from "react";

import {useI18n} from "../i18n";

// Letters in at least 1% of a language's words that common keyboards do not have.
const LETTERS: Readonly<Record<string, readonly string[]>> = {
  lang_babuza_favorlang: ["ṣ", "á", "ë", "ó"],
  lang_kanakanavu: ["ʉ"],
  lang_rukai: ["é", "ɨ"],
  lang_saaroa: ["ʉ"],
  lang_siraya: ["æ", "â"],
  lang_tsou: ["ʉ"],
};

/** Insert a letter at the cursor of a search box. */
export function LetterKeys({languageId, input}: {languageId: string; input: RefObject<HTMLInputElement | null>}) {
  const {tx} = useI18n();
  const letters = LETTERS[languageId];
  if (!letters) return null;
  function insert(letter: string) {
    const box = input.current;
    if (!box || box.value.length >= box.maxLength) return;
    box.focus();
    box.setRangeText(letter, box.selectionStart ?? box.value.length, box.selectionEnd ?? box.value.length, "end");
    // React then reads the new text and keeps the cursor, as if the letter had been typed.
    box.dispatchEvent(new Event("input", {bubbles: true}));
  }
  return (
    <div className="letter-keys" role="group" aria-label={tx("Insert a letter", "插入字母")}>
      {letters.map((letter) => (
        // Keeping the focus in the box keeps a phone's keyboard open.
        <button key={letter} type="button" onMouseDown={(event) => event.preventDefault()} onClick={() => insert(letter)}>{letter}</button>
      ))}
    </div>
  );
}
