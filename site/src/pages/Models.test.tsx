import {render, screen} from "@testing-library/react";

import publisherSource from "../../../publisher/model_catalog.py?raw";
import {I18nProvider} from "../i18n";
import {appFixture} from "../test/fixtures";
import type {ModelEntry} from "../types";
import {Models} from "./Models";

const INTENDED = "Not stated in structured public model metadata.";
const LIMITS = "Machine output may be wrong. It is not expert review, a correction service, or evidence of community endorsement.";
const model: ModelEntry = {
  id: "fixed", repository: "fixture/fixed", task: "translation", url: "https://example.test/fixed",
  license: "cc-by-nc-4.0", languages: ["Amis"], direction: null, framework: "transformers", model_family: "nllb",
  artifact_bytes: null, evaluation_metrics: [], license_source: "not stated in structured metadata",
  intended_use: INTENDED, last_modified: null, limitations: LIMITS, training_lineage: "", browser_service_id: null,
};

afterEach(() => window.localStorage.clear());

it("shows the publisher's fixed notes in Chinese and keeps the authors' own text", () => {
  window.localStorage.setItem("kakarayan-locale", "zh-Hant");
  const data = appFixture();
  data.models.models = [model, {...model, id: "own", repository: "fixture/own", intended_use: "For field recordings."}];
  render(<I18nProvider><Models data={data} /></I18nProvider>);
  expect(screen.getAllByText(/機器輸出可能有誤/u)).toHaveLength(2);
  expect(screen.getByText(/模型中繼資料未說明/u)).toBeInTheDocument();
  expect(screen.getByText(/For field recordings\./u)).toBeInTheDocument();
  expect(screen.queryByText(/Machine output may be wrong/u)).toBeNull();
});

it("translates the exact text that the publisher writes", () => {
  // Python joins adjacent string literals, so the source is compared without their breaks.
  const source = publisherSource.replace(/"\s*\n\s*"/gu, "");
  for (const text of [INTENDED, LIMITS, model.license_source]) expect(source).toContain(text);
});
