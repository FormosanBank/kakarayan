# Learning and model tools

Kakarayan combines cited corpus examples with browser-local study and optional public MT
and ASR services. Corpus lookup does not depend on model availability.

## Study deck

Users can save dictionary entries and sentence records to an IndexedDB deck. A card keeps
its FormosanBank release, corpus, source path, record ID, Formosan form, translation, and
review state. Cards therefore remain traceable even after the public site advances to a new
release.

Review scheduling and interface preferences stay in the browser. Users can export a JSON
backup and restore it on another browser. Imports validate every card before one atomic
merge or replacement transaction. Anki TSV preserves tabs and multiline text with quoted
fields. Clearing site storage removes unexported cards.

## Pronunciation and recording

Microphone access begins only after a direct user action and browser permission. A
recording remains in page memory for local playback, download, or deletion. Kakarayan does
not upload it to its query service.

ASR submission is a separate explicit action. The interface names the provider, describes
what leaves the tab, links to the provider privacy policy, and requires unchecked-by-default
consent for each submission and its current input/language context. Users can keep, play, download, or delete a
recording locally without consenting to ASR.

## Machine translation and ASR

The published model catalogue identifies available FormosanBank Hugging Face services,
language and dialect coverage, tasks, licenses, limitations, and routes. The browser calls
the named provider directly.

Translating into a language with several dialects needs a dialect, because the model otherwise guesses one and
is often wrong. The form takes the site's dialect filter, asks when none is set, and accepts "Not sure".

Translation uses the four FormosanBank NLLB-200 models through the
[`hunterschep/formosan-mt`](https://huggingface.co/spaces/hunterschep/formosan-mt) Space.
Speech recognition uses the `w2v-bert-2.0-formosan-asr` model and its language models through
[`hunterschep/formosan-asr`](https://huggingface.co/spaces/hunterschep/formosan-asr).
Both are free ZeroGPU Spaces under a maintainer's account, because the organization
cannot host Gradio Spaces without a paid plan. The models run on the Spaces' CPUs, so
requests use no ZeroGPU quota and visitors need no Hugging Face account. The Lightsail host
only keeps the Spaces awake
(see [lightsail.md](lightsail.md#space-keep-alive)).

Model requests:

- require explicit consent;
- reject oversized text or audio before upload;
- have timeouts and cancellation;
- show sleeping, connecting, running, success, cancellation, and failure states;
- validate provider output before presenting it;
- do not silently retry indefinitely.

Results retain their submitted text, language, audio, and reference context even if controls
change during a request. Failed saves retain the draft. Harmless tool tabs preserve drafts;
leaving an active recording asks first. Provider retention has not been independently
verified, and cancelling locally does not retract data already received by the provider.

Model output may be wrong and is not a replacement for a speaker, teacher, corpus citation,
or reviewed linguistic analysis. A sleeping external service can take much longer than an
ordinary corpus query.

## Orthography

Orthography tools use reviewed static conversion tables from the current release. They
apply the longest mapping once without cascading replacements. The interface does not infer
an orthography or dialect that the source did not supply.

## Failure isolation

- A model outage does not disable corpus lookup.
- A query outage does not remove saved cards, recordings already in the tab, documentation,
  catalogues, orthography tables, or prepared downloads.
- A static release mismatch prevents mixed corpus data from being shown.
- No learner account or Kakarayan write API exists in v1.

Privacy and third-party boundaries are detailed in
[rights-citation-privacy.md](rights-citation-privacy.md).
