# 47. Export backfilled remediations to a zip bundle

## Status

Accepted

## Context

[ADR 0046](0046-local-backfill-command.md) makes results on one office computer. [DIC-3166](https://linear.app/dicelabs/issue/DIC-3166) writes them to one bundle, and `import_backfilled_remediations` ([DIC-3167](https://linear.app/dicelabs/issue/DIC-3167)) loads that bundle into staging or prod. The import must be able to refuse a bundle for the wrong account, a mixed bundle, or one made by a different pipeline version, so the bundle has to say what it is.

## Decision

`manage.py export_backfilled_remediations --service-account <id> --output <file.zip>` writes one bundle for one service account. It is a plain writer: no import code, no new model fields.

- **One zip file.** One file is one upload to the prod bucket with a write-only token, one checksum to compare, and one thing to move or delete; a folder of thousands of PDFs is thousands of objects, and any could be missed. PDFs are stored without recompression, and the import can read members straight from the zip. The zip is written as `<output>.partial` and renamed when complete, so a half-written bundle never looks finished. It is created owner-only. An output file that already exists is never overwritten.
- **`manifest.json`, at the top of the zip and written last, holds everything but the PDFs:** `format_version` (1; the import refuses a number it does not know), the account (`id`, `name`, `organization`), the versions, and one entry per document with its remediation row, step results, verification results and score. Only named fields are written, so a field added to a model later is not exported by accident. Callback URLs are left out.
- **PDFs sit at fixed names under `files/` in the zip:** `files/<remediation_id>/original.pdf` and `final.pdf`. The manifest gives each file's SHA-256 and size. The import must rebuild storage paths itself from [ADR 0008](0008-storage-layout.md); it must not trust paths from the bundle, and must not extract the zip to disk by member name. Step outputs between the two are not bundled (DIC-3166 asks for original and final only), so artifact rows carry no file location.
- **One account, and how the import can tell.** The manifest records the account's id, name and organization. The import checks all three against the target account. The id alone is not enough: two databases can give the same id to different accounts.
- **Versions.** `versions.pipeline` is the release tag the export ran under. Every exported row's own `pipeline_version` must equal it, or the export stops and lists the versions it found, so a bundle is never mixed. Also recorded: the `opendataloader-pdf` package version and every veraPDF version found on the results. The Accessure jar and Docling versions are not known to the app; the release tag pins them. The import refuses a bundle whose `versions.pipeline` differs from its own.
- **The latest attempt per document.** An older attempt would be a stale answer in prod ([ADR 0014](0014-versioned-retry.md)). Finished attempts of every outcome are exported, including `error` and `noncompliant`, so prod knows they were tried ([ADR 0009](0009-no-retry-mechanism-yet.md)).
- **Unfinished work (`queued`, `running`) is left out.** If a document's latest attempt is unfinished, the document is skipped, and an older finished attempt is not exported in its place. The count goes in the manifest, and the command lists them.
- **Checked while writing.** The original's SHA-256 must equal the row's `content_hash`, and every file a finished row names must exist. Any failure stops the export and leaves no bundle.
- **Takes the backfill lock** so it cannot run beside `local_backfill`. The lock does not stop a worker or the API: the bundle is a snapshot of what finished when the export read it (the rows and their steps are read together, in one database snapshot), not a freeze, so stop the worker first, as for `local_backfill`.
- **Error text is exported as written.** `Remediation.error` and each step's `error` are raw exception text from the pipeline. The API already returns `Remediation.error`; step errors are new to the bundle and may hold file paths or server addresses. Treat the bundle as sensitive. The import must show these as plain text and never use them as paths or commands.
- **Private by default.** The bundle file is created readable by its owner only, since the PDFs can be sensitive.

## Consequences

- The bundle holds a real result for every document it lists, and nothing half-done.
- A backfill split across two releases must be re-run on one release before export.
- Each PDF is read and hashed once while writing; the bundle takes disk space equal to the PDFs.
- The import is a separate ticket. It checks the account, version and each file's SHA-256 before it writes anything.
