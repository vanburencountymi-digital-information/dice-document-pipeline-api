# 48. Import backfilled remediations from a bundle

## Status

Accepted

## Context

[ADR 0047](0047-export-backfilled-remediations.md) writes one zip per service account. [DIC-3167](https://linear.app/dicelabs/issue/DIC-3167) loads it into the target (staging or prod) as finished jobs, so a normal submit of the same file gets the result with no new compute ([ADR 0009](0009-no-retry-mechanism-yet.md), [ADR 0014](0014-versioned-retry.md)). Running it in a one-off Cloud Run job and uploading the bundle are separate work.

## Decision

`manage.py import_backfilled_remediations_from_zip --service-account <id> --bundle <file.zip>` loads one bundle for one service account.

- **Checks first, nothing written.** The manifest is untrusted. The import refuses: an unknown `format_version`; an account whose id, name or organization differs from the target's; a `versions.pipeline` that differs from this app's `PIPELINE_VERSION`; a zip with extra, missing or duplicate members; member sizes that differ from the manifest (checked from the zip's headers before reading); a PDF whose SHA-256 or size differs from the manifest; an original whose SHA-256 differs from its row's `content_hash`; a remediation id that is not a UUID; an `original_filename` that is empty, over 255 characters, is `.` or `..`, or holds a path separator (`/` or `\`) or a control character; a PDF stored compressed (the export stores them as they are, so a compressed one could be a zip bomb); a manifest that repeats a key or holds `NaN`/`Infinity`; text in a JSON field that Postgres cannot store; two entries for one document; a `created_at` in the future or a `completed_at` before `started_at`. Members are read with `zipfile`, never extracted by name, and each read stops at the size the manifest declares.
- **Paths are built here, from [ADR 0008](0008-storage-layout.md), by the same code a normal submit and the pipeline steps use** (one shared builder, not a third copy). The original is `remediations/<account>/<hash>/<filename>`; the final is `remediations/<account>/<hash>/<id>/imported/<filename>`, with `imported` in the step slot. If the final is byte-identical to the original (a job that was already compliant), `final_output_uri` points at the original. Step output files are not bundled, so artifact rows have an empty `output_uri`. `error` text is stored and shown as plain text only.
- **Rows are marked `source = bulk_import`** (new `Remediation.source`; other rows are `api`).
- **A document the target already has is skipped, not overwritten.** If its latest attempt is finished or still queued/running, the document is left alone and listed with the reason. A newer result is never replaced, and a job in progress is never raced. Running the same bundle again skips everything and exits 0. Skipping is not a failure.
- **Remediation ids and timestamps are kept** from the bundle. `created_at` counts toward the account's submission limits ([ADR 0031](0031-api-throttling.md)), so stamping every row "now" would throttle the account. It is set after the insert, since the field fills itself on insert. Kept ids give the files fixed paths: after a crash, a run finds the same paths and can safely rewrite them, since no row owns that id. Because an id comes from an untrusted file, the whole bundle is refused if an id already exists on another account or with another hash; the same account and hash is a re-import and is skipped. Imported rows are finished, so the one-unfinished-attempt-per-document rule never applies to them, and an imported `noncompliant` or `error` row is retried under [ADR 0014](0014-versioned-retry.md) like any other.
- **All or nothing.** (1) Check the whole bundle. (2) Plan against the database to find the skips. (3) Write the files, remembering which this run made (only finals are ever deleted, never an original: its path is shared with normal submits, which may start using it at any moment). (4) In one transaction: lock the account's row (the same row a submit locks, [ADR 0031](0031-api-throttling.md); a submit locks it whenever it is about to make an attempt, with a limit or without), check again that no planned document has gained an attempt, then insert every row, step, verification result and score. The id checks run before any file is written and again in the transaction; a clash that still gets through (the database refuses a duplicate id) is a failure like any other. If the database step fails, nothing is stored and this run's files are deleted, and this is done by catching the failure around the commit, not by a commit hook. A leftover file is harmless, since no row points at it.
- **If a document gains an attempt during the import** (someone submitted it), the default is to stop: delete this run's files, change nothing in the database, exit non-zero. With `--replan-if-changed` the import plans again and retries, up to 3 times, then stops the same way.
- **One at a time.** It takes the backfill lock ([ADR 0046](0046-local-backfill-command.md)); its message is reworded so it does not name only `remediate_manifest_pdfs_local`.
- **Exit codes** follow `export_backfilled_remediations_to_zip`: 0 done (including everything skipped), 1 refused or failed, 2 another run holds the lock.

## Consequences

- Needs a new column, `Remediation.source`.
- After import, a submit of the same file finds the imported row through `latest_for_document`. It is finished, so nothing is queued.
- Files are written before the database commit, so a killed run can leave unreferenced files. Re-running rewrites them.
- A document already in the target is never updated from a bundle. To replace it, use `force` on a submit ([ADR 0014](0014-versioned-retry.md)).
