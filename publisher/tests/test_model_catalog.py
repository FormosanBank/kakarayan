from __future__ import annotations

from typing import cast
from unittest.mock import patch

from publisher.model_catalog import build_model_catalog


def test_public_model_catalog_maps_models_and_services() -> None:
    models = [
        {
            "id": "FormosanBank/nllb200-formosan-en-spm8k",
            "pipeline_tag": "translation",
            "lastModified": "2026-07-16T18:33:01.000Z",
            "cardData": {
                "license": "cc-by-nc-4.0",
                "language": ["ami", "eng"],
                "tags": ["private-no-bible"],
            },
        },
        {
            "id": "FormosanBank/w2v-bert-2.0-formosan-asr",
            "pipeline_tag": "automatic-speech-recognition",
            "lastModified": "2026-07-28T06:48:44.000Z",
            "cardData": {"license": "cc-by-nc-sa-4.0", "language": ["ami"]},
        },
    ]
    spaces = [
        {
            "id": "hunterschep/formosan-mt",
            "runtime": {"stage": "RUNNING", "domains": [{"stage": "READY"}]},
        },
    ]
    with patch("publisher.model_catalog._get_json", side_effect=[models, spaces]) as get_json:
        catalog = build_model_catalog()

    # Without these flags the Hub leaves out licenses, scores, and Space state.
    models_url, spaces_url = (call.args[0] for call in get_json.call_args_list)
    assert "cardData=true" in models_url and "config=true" in models_url
    assert "runtime=true" in spaces_url

    model_rows = cast(list[dict[str, object]], catalog["models"])
    service_rows = cast(list[dict[str, object]], catalog["services"])
    assert [row["task"] for row in model_rows] == [
        "translation",
        "automatic-speech-recognition",
    ]
    translation = next(row for row in model_rows if row["task"] == "translation")
    assert translation["license"] == "cc-by-nc-4.0"
    assert translation["direction"] == "Formosan → English"
    assert "private" in str(translation["training_lineage"]).lower()
    assert service_rows[0]["status"] == "available"
    assert service_rows[0]["api_name"] == "/translate"
    assert service_rows[0]["api_url"] == "https://hunterschep-formosan-mt.hf.space"
    assert service_rows[0]["checked_at"]
    assert "Seediq / Truku" in cast(list[str], service_rows[0]["supported_languages"])
    speech = service_rows[1]
    assert speech["space"] == "hunterschep/formosan-asr"
    assert speech["api_name"] == "/transcribe"
    assert speech["status"] == "unavailable"
    assert len(service_rows) == 2
    assert "Hugging Face" in str(service_rows[0]["third_party_notice"])
