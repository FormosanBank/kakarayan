# Publication and deployment

Kakarayan publishes one immutable data release, activates that exact release in the query
API, and then deploys the matching static site. One workflow does all three, and it runs
by itself after the maintainer pushes to `main`, and daily when FormosanBank has changed:

```text
FormosanBank commit -> build and verify -> published data release
                    -> query API on that release
                    -> Pages built against that API release
```

Pages never deploys a site that points at a missing or different query release.

## Repository configuration

Configured once by an administrator:

1. **Settings > Pages > Source** is **GitHub Actions**.
2. Environments `data-release` and `github-pages` are limited to `main`.
3. Only repository admins can update `main`. A ruleset also blocks force pushes and
   deletion. `production` has no reviewer, so this protects its secrets and the host.
   Keep it on.
4. Environment `production` is limited to `main` and holds two secrets. **Deploy the query
   API** also runs only when the maintainer named in `deploy-api.yml` starts or re-runs it,
   or on the first attempt of the daily release.
   - `LIGHTSAIL_DEPLOY_KEY`: the private half of the restricted deploy key
     ([lightsail.md](lightsail.md#deploy-key)).
   - `LIGHTSAIL_KNOWN_HOSTS`: the host's pinned SSH host key line.
5. Repository variables:
   - `KAKARAYAN_API_URL`: the API's public HTTPS base URL, no trailing slash.
   - `LIGHTSAIL_HOST`: the host's static IP.
6. The software license stays present as `LICENSE.md`.

## Pull request checks

`.github/workflows/ci.yml` runs:
- Python formatting, lint, typing, tests, and dependency audit;
- an API image build, and a restart of the host's own service definition under constant
  requests, none of which may fail;
- frontend audit, lint, typing, unit tests, production build, and site verification;
- the contract and accessibility journey in Chromium, mobile Chromium, Firefox, and WebKit;
- dependency review.

On `main` it keeps the tested API image as an artifact for 90 days. Main repeats only the
Chromium journey, because that run gates the release. The scheduled weekly run covers every engine
and adds the constrained performance profile.

## Release

When CI passes on the maintainer's push to `main`, **Release** starts by itself. It skips
the commit if a newer one is already on `main`. It compares that commit and FormosanBank
`main` with the latest published data release:

- If FormosanBank changed, or any Kakarayan file outside `site/`, `docs/`, `deploy/`,
  `.github/`, and the root Markdown files did, it runs a full release. Changes to
  `publisher/`, `schemas/`, or `api/contract.json` also turn on `verify_determinism`.
- Otherwise it redeploys the API and Pages with that release, without rebuilding data.

Once a day, **Release** also compares FormosanBank `main` with the live site. If they match,
it does nothing. If not, it releases the current Kakarayan `main` with one batch of changes,
using the rules above. The API image for that commit must still be available, and CI keeps it
for 90 days. If it has expired, re-run CI for that commit.

Nobody reviews the data before an automatic release. It stops before publishing if a corpus
is gone, or if any record count in the manifest is down more than 5% from the latest release.
GitHub marks the run as failed, and later automatic rebuilds stop too until the source is
fixed or you review the change and dispatch **Release** yourself, which skips this check.

To release by hand, dispatch **Release** on `main` with:

- `source_ref`: the FormosanBank branch, tag, or commit, usually `main`;
- `dry_run`: `true` to build and validate only;
- `verify_determinism`: `true` only for publisher or schema changes. A second job repeats
  the complete build in parallel, and publication waits for identical manifests.

The workflow:

1. Resolves the source ref once and requires successful main CI for the dispatched commit.
2. Builds the release, verifies schemas, SQLite, checksums, inventory, source identity, and
   rights, and reconciles every prepared format against the database.
3. Starts the API on the verified database. About 1,000 sampled real records and queries
   (`api/benchmark.py --sample-database`) must return 200 and meet a latency budget the first
   time they are asked. The repeated query benchmark must also meet its budgets. The API log
   is kept with the measurements.
4. Uploads the assets in parallel, verifies each one against the manifest, and publishes the release.
   A partially uploaded draft from an interrupted run resumes only when every existing asset
   matches. Published releases are never changed.
5. Deploys the API (**Deploy the query API**).
6. Deploys Pages for the same release (**Deploy GitHub Pages**) and verifies the live site.

Lookups stay available during a release. The API keeps serving the previous release next to
the new one until the next deploy, and Caddy holds requests for the seconds its container
restarts. The exception is a release that changes the read-model version: the API cannot open
the older database, so open pages must update.

## Smaller deploys

- **Frontend only:** dispatch **Deploy GitHub Pages** with the release the API already
  serves. No data is rebuilt.
- **API code only:** dispatch **Deploy the query API** with the current release, then
  Pages if the frontend changed. The read-model version must still match the release.
- **Publisher or schema changes:** run a full **Release**.

## Local full-release rehearsal

Use a clean FormosanBank checkout and new output paths:

```bash
SOURCE_COMMIT="$(git -C /absolute/path/to/FormosanBank rev-parse HEAD)"

uv run python -m publisher.cli \
  --repo /absolute/path/to/FormosanBank \
  --output build/data-release \
  --source-commit "$SOURCE_COMMIT" \
  --refresh-models \
  --compress-database \
  --release-only

uv run python -m publisher.verify_release \
  --release build/data-release \
  --max-artifact-mib 2048
```

To try the release locally:
1. Activate it outside the release directory:
   ```bash
   uv run python -m api.prepare_release \
     --manifest build/data-release/release-manifest.json \
     --data-root build/active
   ```
2. Start the API with `build/active/current/formosanbank.sqlite` and its manifest.

## Rollback

Data releases are immutable, and the host keeps the previous generation.

1. Dispatch **Deploy the query API** with the prior release ID, from a `main` commit whose
   read model matches that release. `deploy.sh` reselects the retained generation without
   downloading it again.
2. Dispatch **Deploy GitHub Pages** with the same prior release ID.

The next push to `main` or daily check deploys the newest data again. To stay rolled back, disable the
**Release** workflow in the Actions tab until the fix is ready.

`deploy.sh` also rolls back by itself when activation, readiness, or its smoke queries fail.

## Failure recovery

- A failed build publishes nothing.
- A failed API deploy leaves the previous image, settings, and data serving.
- A failed Pages build leaves the current site in place.
- A release mismatch makes Pages stop before upload.
- Generated local `build/` output is disposable; source XML and published releases are not.

## Monitoring

**Monitor** is scheduled every 30 minutes against the public API, but GitHub delays and skips
scheduled runs. In November 2026 they were usually about 7 hours apart, so do not rely on it
to catch an outage quickly. It checks readiness, release identity, and one real query, opens
an issue when they fail, and closes it on recovery.

Daily, it opens an issue when the live data is more than 7 days behind FormosanBank `main`.

GitHub pauses scheduled workflows after 60 days without repository activity.
