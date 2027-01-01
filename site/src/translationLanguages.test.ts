import {preferredTranslations} from "./translationLanguages";

it("shows other languages only when the chosen one has nothing", () => {
  const chinese = {xml_lang: "zho", text: "水"};
  const english = {xml_lang: "eng", text: "water"};
  expect(preferredTranslations([chinese, english], "eng")).toEqual([english]);
  expect(preferredTranslations([chinese], "eng")).toEqual([chinese]);
  expect(preferredTranslations([], "eng")).toEqual([]);
});
