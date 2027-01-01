# API contract

Kakarayan exposes two versioned public interfaces:

1. Small static metadata documents served with the site.
2. One required read-only query API for interactive corpus operations.

OpenAPI is available from the query service at `/openapi.json` and `/docs`.

## Release rule

The current static `meta.json` identifies the release the interface expects. Every
interactive route includes that release ID:

```text
/v1/releases/{release_id}/...
```

The API serves the current release and the one before it, so a page that was open during a
release keeps working. Any other release ID returns 404 `release_not_found`. Clients should
call `/readyz` on startup and require static metadata's release in its `releases` list.

## Static metadata

Production base URL:

```text
https://formosanbank.github.io/kakarayan/api/v1/
```

| Document | Contents |
| --- | --- |
| `meta.json` | Release, source, publisher, and contract identity |
| `languages.json` | Display names, identifiers, capabilities, translation languages, and counts |
| `corpora.json` | Corpus scopes, languages, source paths, rights, translation languages, and counts |
| `rights.json` | Reviewed central and corpus-specific rights decisions |
| `models.json` | Public MT and ASR model catalogue |
| `orthography.json` | Reviewed orthography tables |
| `content.json` | Reviewed learning-content registry |
| `downloads.json` | Curated prepared artifacts and checksums, added during Pages assembly |

Each document uses the envelope in `schemas/static-api.schema.json`. Consumers read its
`data` member only after checking `schema_version`, `release_id`, `source.commit`, and
`kakarayan.commit`.

## Service routes

| Route | Purpose |
| --- | --- |
| `GET /healthz` | Process liveness only |
| `GET /readyz` | Active release readiness and identity |
| `GET /v1/meta` | Active release metadata |
| `GET /v1/languages` | Language catalogue |
| `GET /v1/corpora` | Corpus catalogue |
| `GET /v1/rights` | Rights catalogue |
| `GET /v1/models` | Model catalogue |
| `GET /v1/downloads` | Prepared-download catalogue |
| `GET /v1/releases/{release}/languages/{id}` | One language |
| `GET /v1/releases/{release}/corpora/{id}` | One corpus |
| `GET /v1/releases/{release}/texts/{id}` | Bounded text metadata and text-owned tiers |
| `GET /v1/releases/{release}/sentences/{id}` | Bounded nested sentence detail |
| `GET /v1/releases/{release}/translation-languages` | Translation-language counts |
| `GET /v1/releases/{release}/dictionary` | Dictionary summaries |
| `GET /v1/releases/{release}/concordance` | Sentence summaries |
| `GET /v1/releases/{release}/frequencies` | Bounded token frequencies |
| `GET /v1/releases/{release}/summaries` | Corpus summary and distributions |
| `GET /v1/releases/{release}/datasets/preview` | At most 250 projected rows |
| `GET /v1/releases/{release}/datasets/export` | Streamed CSV, TSV, or JSON Lines export |
| `GET /v1/releases/{release}/datasets/export-package` | S/W/M tables in one ZIP |

## Search

Dictionary and concordance routes require:

- `q`: 1 to 2,048 characters;
- `language_id`: one FormosanBank display-language identifier;
- `direction`: `formosan` or `translation`;
- `match`: `exact`, `prefix`, or `contains`.

Optional filters are `corpus_id`, `dialect`, `translation_language`, and repeated
`requirement` values. Concordance requirements are `translation`, `audio`, `phonology`,
`interlinear`, or `unclear`.

In a Formosan dictionary lookup, `translation_language` is a preference: an entry without any
meaning in that language returns its meanings in the others, each with its `xml_lang`.

Example reverse dictionary lookup:

```http
GET /v1/releases/fb-20260811-abcdef12/dictionary?q=good&language_id=lang_amis&direction=translation&translation_language=eng&match=exact&limit=25
```

Search meaning is defined in [search-semantics.md](search-semantics.md). The server queries
publisher-produced canonical columns; clients must not invent another normalization pass.

Initial dictionary results contain a headword, language-tagged `meanings`, scope, counts,
citations, and a small example set. Each meaning has `text` and `xml_lang`. Concordance
results contain sentence summaries and a detail identifier. Full words, morphemes, forms,
phonology, translations, and audio are returned only by the sentence detail route.
Detail expansion is capped at 2,500 rows and 2 MiB. `detail_truncated=true` identifies a
shortened display; the source path and XML ID remain available for the authoritative record.
Interactive response schemas are defined in `api/contracts.py`, exposed in OpenAPI, and
compiled into browser validators at build time.
Audio entries preserve the XML reference and provide ordered, release-pinned `playback_urls`
when FormosanBank declares a public audio mirror. Those URLs resolve the XML `file` and use
a clip-local timeline. Raw `url` and `source` fallbacks retain the source-recording timeline,
so clients must apply the entry's `start` and `end` offsets when playing them.

## Pagination

`limit` is between 1 and 1,000 and defaults to 25. Search and frequency responses return an
opaque `next_cursor` when another page exists. Cursors are keyset positions bound to the
release and query. Do not decode them or reuse one after changing any query parameter.

Changing `limit` while retaining the same query and cursor does not duplicate or skip
records.

## Dataset preview and export

Dataset routes accept the same scope, direction, match, translation-language, and tier
requirements as search. Set `record_level=sentence|word|morpheme`. Repeated `field`
parameters select columns valid for that level. Shared columns include:

```text
id xml_id parent_id text_id sentence_id word_id position form standard original
alternate_forms translations phonology audio unclear language_id corpus_id dialect source_path
```

Sentence rows also support `tokens`, `token_count`, and `source`. W and M rows support
`class` and `sclass`. Invalid level and field combinations return 422. Tier values belong
only to the selected owner. Parent identifiers support lossless joins across S, W, and M.

Selecting `field=translations` expands owner-level TRANSL elements into headers such as
`translation_eng_1` and `translation_zho_1`; repeated values in one language receive
increasing suffixes in XML order. Preview and export report the expanded names in their
`fields` value. Empty cells mean that owner has no matching TRANSL element. Selections wider
than 256 generated TRANSL columns return `422 dataset_too_wide`.

Set `complete_fields=true` to exclude rows missing any selected optional tier or attribute.
The Research builder defaults to this mode and lets users turn it off. The API default is `false`, so records with a
missing optional tier remain in the result with empty cells.

Preview returns at most 250 rows and reports `record_level`, `estimated_rows`, `selected_rows`,
`returned_rows`, and `truncated`. `selection_rows` (default 1,000, maximum 100,000) defines
the export window used to discover translation columns. Export requires `max_rows` from
1 through 100,000 per selected level and accepts `format=csv|tsv|jsonl`. Rows are streamed
with a 512 MiB response cap, finite deadline, and cancellation checks through serialization.
There is no full-result memory buffer. CSV and TSV
cells beginning with spreadsheet formula characters are escaped.

For `export-package`, repeat `record_level` and pass level-specific fields as
`sentence_field`, `word_field`, and `morpheme_field`. The response contains one table per
selected level plus `manifest.json`.

`preflight=true` on either export route checks the release, scope, rights, and parameters
without scanning data. It does not reserve capacity or guarantee later completion. The UI
preflights before starting a native download. Each actual export revalidates the request.

Full-corpus work still belongs to prepared downloads. Custom exports are finite and run in
the request, with no background job in v1.

The UI recipe format is defined by `schemas/export-recipe.schema.json`. Publisher execution
and the HTTP export share the same level, column, completeness, and matching semantics.

## Errors

Errors use:

```json
{
  "error": {
    "code": "invalid_parameter",
    "message": "Human-readable explanation",
    "status": 422
  }
}
```

Clients should branch on `code`. Expected categories include invalid input, release
mismatch, missing records, rate limiting, excessive query work, rights denial, and service
not ready. A `rate_limited` response uses status 429 and includes `Retry-After`. A
saturated query pool returns `503 server_busy` with the same header instead of waiting
indefinitely.

## HTTP and privacy behavior

- Successful release-scoped GET responses cache publicly for five minutes; response fixes
  do not change the underlying immutable release. For a day after that, browsers that support
  `stale-while-revalidate` show their copy of a lookup while they refresh it. Exports do not.
- Catalogue responses use a short public cache.
- Readiness and error responses are not treated as immutable data.
- CORS accepts only configured exact origins and never credentials.
- The surface is GET-only and uses parameterized SQL templates.
- Operational records include method, route template, status, duration, bytes, release ID,
  queue wait, database-slot time, serialized rows, final stream outcome, and failure code.
  They exclude URLs, client IPs, raw queries, sentence text,
  recordings, and model input.
- `Server-Timing` reports time to response headers, not export completion. Final logs include
  body delivery. Database-slot time includes serialization while holding the cursor, not
  only SQLite execution. The API cannot measure time spent inside Hugging Face services.

## Request controls

The single production API process uses per-IP token buckets:

- 300 sustained requests per minute, with up to 60 immediate requests after an idle period;
- 10 sustained dataset exports per minute, with up to 10 immediate exports after an idle
  period;
- 2 SQLite queries executing at once across all users;
- 1 dataset or aggregate query executing at once, preserving the other lane for lookup.

Export requests consume both kinds of request token. Preflight consumes only a general token.
Requests above the rate return 429.
Database work above the concurrency limit waits for at most one second, then returns
`503 server_busy`. `/readyz` checks the already-validated active manifest without entering
the database queue. Normal queries, previews, and exports also have hard deadlines so an
abandoned request cannot hold capacity indefinitely. `/healthz`, `/readyz`, and CORS
`OPTIONS` requests do not consume tokens.

These counters live in the one API process and reset when its container restarts. They are
not a billing, identity, or access-control system. CORS controls browser origins only;
command-line and server clients may call the public API directly.

## JavaScript example

```js
const release = "fb-20260811-abcdef12";
const query = new URLSearchParams({
  q: "fangcalay",
  language_id: "lang_amis",
  direction: "formosan",
  match: "exact",
  limit: "25",
});
const response = await fetch(
  `https://API_HOST/v1/releases/${release}/dictionary?${query}`,
);
if (!response.ok) throw new Error(`Kakarayan API ${response.status}`);
const page = await response.json();
```

Kakarayan does not maintain separate JavaScript, Python, or R client packages in v1. The
HTTP and schema contracts are the supported integration surface.

## Runtime configuration

The serving process requires a database and active manifest prepared before startup:

| Variable | Purpose |
| --- | --- |
| `KAKARAYAN_DB_PATH` | Local immutable SQLite path |
| `KAKARAYAN_RELEASE_MANIFEST_PATH` | Local active manifest path |
| `KAKARAYAN_PREVIOUS_RELEASE_DIR` | Retained previous release, served when its read model matches; default `/data/previous` |
| `KAKARAYAN_SQLITE_SHA256` | Optional independently expected expanded checksum |
| `KAKARAYAN_CORS_ORIGINS` | Comma-separated exact origins |
| `KAKARAYAN_QUERY_STEP_LIMIT` | SQLite progress callbacks allowed per request; default 2,000,000 |
| `KAKARAYAN_REQUESTS_PER_MINUTE` | Sustained requests per minute per client IP; default 300 |
| `KAKARAYAN_REQUEST_BURST` | Immediately available general tokens; default 60 |
| `KAKARAYAN_EXPORTS_PER_MINUTE` | Sustained exports per minute per client IP; default 10 |
| `KAKARAYAN_EXPORT_BURST` | Immediately available export tokens; default 10 |
| `KAKARAYAN_QUERY_CONCURRENCY` | SQLite queries executing together; default 2 |
| `KAKARAYAN_ANALYTICAL_QUERY_CONCURRENCY` | Dataset and aggregate queries executing together; default 1 |
| `KAKARAYAN_QUERY_QUEUE_WAIT_SECONDS` | Maximum wait for a query slot; default 1 |
| `KAKARAYAN_QUERY_TIMEOUT_SECONDS` | Normal query deadline; default 10 |
| `KAKARAYAN_DATASET_PREVIEW_TIMEOUT_SECONDS` | Dataset preview deadline; default 15 |
| `KAKARAYAN_DATASET_EXPORT_TIMEOUT_SECONDS` | Dataset export deadline; default 120 |
| `KAKARAYAN_SQLITE_CACHE_MIB` | Persistent cache per pooled SQLite connection; default 64 MiB |
| `KAKARAYAN_SQLITE_MMAP_MIB` | Immutable database mapping ceiling per connection; default 2,048 MiB |

Use `python -m api.prepare_release` during deployment. Runtime startup never downloads or
decompresses a release.
