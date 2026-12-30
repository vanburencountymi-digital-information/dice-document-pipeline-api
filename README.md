# Dice Document Pipeline API

A Django API that takes an uploaded PDF and checks it against accessibility standards (WCAG 2.1 AA / PDF/UA-1). Upon failure, it runs the document through an automated remediation pipeline (OCR, tagging, metadata fixes, alt text, link repair) before re-checking it.

## Setup

Docker only — the current implementation depends on Postgres, Java/veraPDF, and the OpenDataLoader hybrid server.

### 1. Docker

```bash
cp .env.example .env   # then set SECRET_KEY (see comment in the file); DATABASE_URL is prefilled
```

For local development, set `REQUIRE_HTTPS=False` to `.env`.

Other make commands include:

```bash
make init             # first time only convenience method: build the images, migrate, then start the app
make build            # rebuild the images (needed after ANY app source change, not just requirements*.txt/Dockerfile* — the app image doesn't live-mount source)
make migrate          # apply migrations to the running Postgres
make migrations       # generate new migration files from model changes (rebuild after)
make up               # start the app (without rebuilding or migrating)
make down             # stop everything
make recreate         # a convenience method that bundles down, build, and up - use when you edit .env on an already-running container

make shell            # shell inside the app container
make pyshell          # Django shell (manage.py shell) inside the app container
make test             # run the test suite

make verapdf-version  # confirm veraPDF/Java installed correctly
```

The app runs at `http://localhost:8000`.

### 2. Install the git hooks (if making changes)

Linting and type checking (ruff + mypy) run automatically on commit via pre-commit, and commit messages are checked against [Conventional Commits](https://www.conventionalcommits.org/) (`fix:`/`feat:`/etc. — see ADR 0012, this is what drives automatic version tagging).

Both run on your host machine's `git commit`, not inside Docker:

```bash
pip install pre-commit
pre-commit install --hook-type pre-commit --hook-type commit-msg
```

> [!CAUTION]
> This be careful with squash-merging PRs - make sure the new commit message follows conventional commits, so that a new version is correctly issued.

### 3. Optional: use S3-compatible storage locally

By default, files are stored on local disk (`./media`). To instead exercise the same storage backend staging uses (ADR 0018) — a real object store, not local disk — bring up the bundled [Garage](https://garagehq.deuxfleurs.fr/):

```bash
make garage
```

Garage is deliberately excluded from plain `make up`/`make recreate` (it's behind a Compose profile) — `make garage` is the only thing that starts it, and it also pulls the pinned image and force-recreates the container, so it's safe to re-run any time you want a clean restart.

Garage needs its single-node "cluster" layout applied and a bucket + key created once before it's usable — unlike a lot of S3-compatible tools this can't be a single command, since Garage is built around a distributed-cluster model even when you're only running one node. Run these once:

```bash
# Find your node's ID (a long hex string) — it has no role assigned yet.
docker compose exec garage /garage status

# Assign it a single-node layout and apply it (bump --version if this isn't the first apply).
docker compose exec garage /garage layout assign -z dc1 -c 1G <node ID from above>
docker compose exec garage /garage layout apply --version 1

# Create a bucket, a key, and grant the key access.
docker compose exec garage /garage bucket create dice-local
docker compose exec garage /garage key create dice-local-key
docker compose exec garage /garage bucket allow --read --write --owner dice-local --key dice-local-key

# Print the access key ID / secret access key you'll need below.
docker compose exec garage /garage key info dice-local-key --show-secret
```

> [!NOTE]
> These are the current Garage v2.4.1 CLI commands per its own quick-start docs. If a command errors, check `docker compose exec garage /garage --help` (or the subcommand's own `--help`) — exact flags occasionally shift between Garage releases.

Then add the printed access/secret key to `.env` and `make recreate`:

```bash
S3_BUCKET_NAME=dice-local
S3_ENDPOINT_URL=http://garage:3900
S3_ACCESS_KEY=<printed above>
S3_SECRET_KEY=<printed above>
S3_REGION_NAME=garage
```

You can check if garage is correctly hooked up, or if an object exists inside of garage, with `default_storage`:
```
make pyshell
from django.core.files.storage import default_storage
default_storage.__class__ # Should be storages.backends.s3.S3Storage
default_storage.exists("remediations/<service_account_id>/<remediation_id>/filename.pdf")
# Like: default_storage.exists("remediations/1/402da5654f5cb986c12577a5f2c3aa8b415440c52fcb32bebd81958190a2da43/Wikipedia-Article.pdf")
# should return `True` if the file exists and `False` if it doesn't
```

## Pipeline steps

If all steps are enabled via environment variable, a document upload runs through the following steps in order (see [ADR 0003](docs/adrs/0003-pipeline-steps-and-branching.md) and [ADR 0045](docs/adrs/0045-standard-releases-and-accessure.md)):

1. `PrecheckService` → Verify with veraPDF
2. `PageOrientationService` → Turn sideways or upside-down scans upright (Tesseract, [ADR 0052](docs/adrs/0052-turn-scanned-pages-upright-before-ocr.md))
3. `OCRService` → OCR + build tagged PDF via OpenDataLoader
4. `FontRepairService` → Repair font `ToUnicode`/`CIDSet` (pikepdf)
5. `MetadataService` → Fix metadata (pikepdf) — `MarkInfo`/`Lang`/title/tab-order
6. `LinkService` → Tag links (pikepdf)
7. `AltTextService` → Alt text (Claude Vision)
8. `ContentCheckService` → List vague link text for a person to check; never stops the pipeline (pikepdf)
9. `PostCheckService` → Verify with veraPDF


## Testing the API

The API authenticates requests with a token tied to a `ServiceAccount`. To set one up:

1. Create an admin login (first time only): `docker compose run --rm app python manage.py createsuperuser`, then log in at `http://localhost:8000/admin/`.
2. In the admin, go to **Organizations** → **Add**, enter a name, and save. Then go to **Service accounts** → **Add**, pick the organization, enter a name for the account (e.g. `test-service-account`) and a name for its first token (e.g. `first-token`), and save. The token appears at the top of the page, **only this once** — save it. Open the account to see its webhook secret (only needed if you use webhooks, to check they came from us).

3. Need another token later (e.g. you lost it)? In the admin, go to **Service accounts**, open the account, and click **Issue a new token** (top right). Give the token a name. The token appears at the top of the page, only that once. Older tokens keep working. To switch a token off, go to **Service account tokens**, tick it, and delete it. **Regenerate webhook secret** (also top right of the account page) makes a new one, shown on the account page; whoever checks our webhooks must be updated.

More on organizations, accounts and limits: [Admin guide](docs/admin-guide.md). To process a website's old documents in bulk, see [Backfill](#backfill).

### In the browser

The easiest way to try the API: open `http://localhost:8000/api/docs/` (or `/api/docs/` on wherever you've deployed it).

1. Click **Authorize**, enter `Token <your token>` (the word `Token`, a space, then your token), and click **Authorize**.
2. Pick an endpoint, click **Try it out**, fill it in (for `submit-document`, choose your PDF), and click **Execute**.

Nothing to install. Your browser sends the file as-is. The page also lists every endpoint and what it returns. For `document-download`, a **Download file** link appears under the response once it finishes.

### With Postman

> Postman's web version can damage uploaded files (its Cloud Agent re-encodes them as text, so the PDF arrives corrupted). Use the browser page above, the Postman desktop app, or `curl` instead.

#### Submit a document

1. New request: `POST http://localhost:8000/api/submit-document/` (or whatever URL you've deployed to)
2. Headers: Key: `Authorization`, Value: `Token <the token you saved from the admin>`
3. Body: Choose `form-data` radio button. Add key `file`, change its type (in next column) from "Text" to `File`, and pick a PDF.
   - Optional: add a key `callback_url` (type Text) with the URL to notify when the job finishes, e.g. `https://example.com/webhooks/remediation`. See [Get a webhook instead of polling](#get-a-webhook-instead-of-polling) below.
4. Send. The response is the remediation job, with `status` `queued`. The worker processes it in the background; check its status (below) or register a webhook to find out when it's done.

The response will contain an `id` field with the remediation job id and a `document_id` that is a hashed key for your document; save this if you want to check status later.

#### Resubmit a document

A document that has been processed by the pipeline is hashed, so that future attempts of the same file by the same service account return the previous result without re-running the whole pipeline.

If you would like to force re-running the pipeline, such as during testing, click the radio button for `form-data` and next to the `file` key, add a second key, `force`, type Text, value `true`.

To get a finished result without ever starting a new job, add `dedupe_only`, type Text, value `true`. You get `200` if the **latest** run of this file is finished and would be reused. Otherwise you get `404` with `"code": "no_finished_result"` in the body: the file is new to this account, the latest run is still queued or running, or it failed and is due for a retry (see [Setting a Retry Floor](#setting-a-retry-floor)). Match on `code`, not on the wording of `detail`. It can't be combined with `force`.

#### Check a submitted document's status

Submissions return right away with `status` `queued`; the worker processes them in the background. To see how a job is doing, use the `document-status` endpoint:

1. New request: `GET http://localhost:8000/api/document-status/<document_id>/`, using the `document_id` from the submit response.
2. Same `Authorization` header as above.

You should see `status` in the response:

- `queued`: waiting for the worker.
- `running`: in progress.
- `compliant`: the final check passed (or the document was already compliant).
- `noncompliant`: the final check ran and still found problems. The `verification_results` list them, and a partly-fixed document is still available to download.
- `error`: something crashed, or the final check couldn't run.
- `skipped`: the job finished, but the final check is switched off, so we can't say if it's compliant.

#### Download the finished document

1. New request: `GET http://localhost:8000/api/document-download/<document_id>/`, using the `document_id` from the submit response.
2. Same `Authorization` header as above.

This returns the actual PDF file, not JSON. It works even if the job is `noncompliant` or `error` — a partially-fixed document is still returned if any remediation happened before the problem. If there's no file yet (still `queued` or `running`) or the `document_id` is unknown, you get a `404` with a short JSON message instead.

#### Get a webhook instead of polling

Add a `callback_url` key (type Text) to the submit request's `form-data` body. It must be a public `https://` address; internal or private addresses are rejected with a `400`. When the job finishes, we'll POST a small JSON notice to that URL instead of you having to poll `document-status`. It includes the job's `status`, a `download_url` you can `GET` right away, the `pipeline_version` that processed it, and its `verification_results` (the veraPDF checks, same as `document-status` shows). Multiple different callers can each submit the same document with their own `callback_url` and all get notified independently.

## Backfill

A backfill processes a website's old documents in bulk. It runs on one computer, then the results are moved to staging or production:

1. Process the PDFs on your computer (`remediate_manifest_pdfs_local`).
2. Export the finished results to a zip file (`export_backfilled_remediations_to_zip`).
3. Import the zip file into staging or production (`import_backfilled_remediations_from_zip`).

Steps, commands and account setup: [Backfill guide](docs/backfill.md).

## Worker Queue

`make up` also starts a `worker` container. Uploads don't get processed inside the upload request; they're put in a queue (a table in Postgres), and the worker picks them up and runs the pipeline in the background ([ADR 0020](docs/adrs/0020-database-backed-task-worker.md)). Watch it with `docker compose logs -f worker`. If uploads sit at `queued`, the worker isn't running.

Finished task records pile up in that table over time. Clear out old ones with `docker compose run --rm app python manage.py prune_db_task_results`; in a real deployment, run on a schedule.

## Deploying

- **Staging** updates itself on every merge to `main`: [docs/deploying-staging.md](docs/deploying-staging.md) ([ADR 0022](docs/adrs/0022-automated-staging-deploys.md)).
- **Production** is set up once, then you promote a version that is already running on staging: [docs/deploying-prod.md](docs/deploying-prod.md).
- **The Google Cloud setup** for both is described in OpenTofu files, so change settings there, not in the Console: [`deploy/terraform`](deploy/terraform/) ([ADR 0040](docs/adrs/0040-shared-opentofu-module-for-staging-and-prod.md)).
- **What each deploy setting means** (`SECRET_KEY`, `ALLOWED_HOSTS`, `S3_*` and so on): [Settings reference](docs/deploying-prod.md#settings-reference).

## Dependency Upgrades

### Setting a Retry Floor

By default, re-running the same document from the same service account returns the result from the previous run unless `force=True` has been passed in with the `POST`.

However, upgrading a major dependency might mean that jobs that previously ended `noncompliant` or `error` would now pass with the current pipeline. You can set the retry floor to any version of the pipeline that has previously run a remediation job via the admin panel. If a file from a previous `noncompliant` or `error` job that was run on a version of the pipeline older than the floor is sent by the same service account, it will automatically be retried to see if the version change has corrected whatever previously caused the file to fail.

### Upgrading the Document Pipeline

We use standard releases ([ADR 0045](docs/adrs/0045-standard-releases-and-accessure.md)):
- **OpenDataLoader and Docling:** versions set in `requirements.txt` and `requirements-opendataloader-hybrid.txt`.
- **Accessure:** writes the tags. Its version is set in the `Dockerfile`.

Use this section before accepting a new version of anything that reads or tags PDFs: Docling, OpenDataLoader, Accessure, or torch. A passing veraPDF score alone is not enough. A new version can pass veraPDF and still lose headings, split lists or repeat text.

**What the checks are.** Both need the real `opendataloader-hybrid` container running, so neither is part of `make test` or CI. They are manual checks around an upgrade.
- `make check-pdf-quality` is the main one. It runs the real pipeline (no alt text) on every slice in `remediation/tests/fixtures/edge-cases/boc1020-*.pdf` and compares with the saved results in `remediation/tests/fixtures/quality_baseline/`. It counts headings, list items, tables (and whether they have header cells), figures (and placeholder alt text like "image 6"), blank pages, repeated or lost text, text with no tag (screen readers skip it), and veraPDF failures after each step. For the pages with a transcription (`remediation/tests/fixtures/ocr_truth/`), it also scores words, numbers and reading order. It fails if anything got worse.
- `make check-ocr-regression` is thinner: it compares text and tag counts of the PDFs in `remediation/tests/fixtures/original/` and `edge-cases/` against `remediation/tests/fixtures/ocr_regression_baseline/`. Any fixture without a saved fingerprint stops it, so record one first with `make check-ocr-regression ARGS=--record` (from the production setup).

**Steps**
1. **Keep the old results.** The saved results come from the production setup. Never record them from the version you are testing.
2. **Run the unit tests:** `make test`. This also checks the page transcriptions.
3. **Start the hybrid container fresh.** It can run out of memory after about 25 documents, and then the reports measure untagged PDFs. The report records this as a failed step and the compare refuses to use it. If you see it, restart the container between slices.
4. **Run `make check-pdf-quality`, then `make check-ocr-regression`.** Both read the saved results from your checkout, so a re-recorded set is used straight away.
5. **Read what changed, even when nothing failed.** Lists, tables, figures and word counts are shown but never fail the check on their own. Open the pages the compare lists.

**Accept the new version only if:**
- no step failed in any report,
- headings, lists and tables are equal or better than the saved results (not only veraPDF and text),
- veraPDF failures are equal or fewer for every rule,
- the page transcriptions score equal or better,
- you checked any difference you can't explain, such as a list that split into three.

**On a computer with little memory,** run the same checks in small groups with `scripts/check-quality.sh`. It restarts the hybrid container before each group, so stop any local processing first. It never re-records the saved results. `fixtures` fails if any output changed. `slices` fails only if something got worse, so still read `compare.txt`. Build the images first, and have `curl` installed.

```bash
scripts/check-quality.sh slices my-label     # like make check-pdf-quality
scripts/check-quality.sh fixtures my-label   # like make check-ocr-regression
JAR=/path/to.jar scripts/check-quality.sh slices other-label   # try another Accessure jar
```

Results go to `~/dice-quality-runs/`. A `JAR=` file runs with your `.env` secrets, so only use one you trust.

If a change is real and wanted (for example a bug fix), re-record the saved results from the production setup in the same pull request, and say why in the description. For the fingerprint check that is `make check-ocr-regression ARGS=--record`.

Not covered: alt text quality (alt text is skipped), the wording of headings, and peak memory (use `docker stats`). Check those by hand.

**Comparing two versions by hand.** To compare against something other than the saved results, write a report with each version and compare:

```bash
# 1. With the current setup running: write one report per PDF
make pdf-quality-report ARGS="--run-pipeline --output-dir /tmp/reports/old remediation/tests/fixtures/edge-cases/boc1020-*.pdf"
# 2. Switch to the new version, then do the same into another folder
make pdf-quality-report ARGS="--run-pipeline --output-dir /tmp/reports/new remediation/tests/fixtures/edge-cases/boc1020-*.pdf"
# 3. See what got worse, what got better, and which pages changed
make pdf-quality-compare ARGS="/tmp/reports/old /tmp/reports/new"
```

Add `--truth-dir remediation/tests/fixtures/ocr_truth` to the report step to score the transcribed pages, and `--fail-on-regression` to the compare step to make it exit with an error if anything got worse.

### VeraPDF

This repo currently validates against PDF/UA-1, not the newer PDF/UA-2, because PDF/UA-2 targets PDF 2.0's structure model and none of the available tooling (OpenDataLoader, pikepdf) produces PDF 2.0 output yet.

If the veraPDF version in the `Dockerfile` is ever upgraded, re-run `manage.py extract_verapdf_profile --jar-path <path to the new cli jar>` to refresh `remediation/adapters/verification/pdfua1_catalog.json`, then review `remediation/adapters/verification/severity.py`'s severity tables against whatever changed before bumping `BUILT_AGAINST_VERAPDF_VERSION`.


---- Notes for later, ignore for now----

## Historical Data

## Problem Definition

In the first half of 2026, Jerry Happel and Drake Olejniczak from the [Van Buren County Digital Information Department](https://vanburencountymi.gov/departments/departments-offices/digital-information/) were facing an interesting and pressing problem: the [Van Buren County website](https://vanburencountymi.gov) contained almost 4000 media files, including thousands of PDF files that would not meet the WCAG 2.1 Level AA technical standard required by ADA Title II web and mobile accessibility compliance.

## History: the v1 prototype

Their first answer, [Dice Document Pipeline](https://github.com/vanburencountymi-digital-information/dice-document-pipeline), proved AI-assisted remediation could work at high quality: it drove Adobe Acrobat Pro through COM automation to OCR and auto-tag PDFs on a Windows desktop, then ran a Python pass for Claude-assisted alt text and compliance scoring. It batch-remediated over a thousand documents successfully, but needed a Windows desktop with Acrobat installed and a person to manually scrape, download, and re-upload documents — not something that scales to an ongoing pipeline.

This repo is a from-scratch rebuild as a proper API: Django + DRF, no Windows/Acrobat dependency, engine choices re-evaluated rather than inherited from v1 (see the ADRs linked above for what was kept, what changed, and why).
