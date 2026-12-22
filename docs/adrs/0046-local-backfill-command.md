# 46. Local backfill from a frozen manifest

## Status

Accepted

## Context

Backfilling the WordPress sites' existing PDFs on prod's Cloud Run worker costs about $0.45 of compute per 100 pages. One office computer can do the same work overnight for free. The computer must only produce results: [DIC-3166](https://linear.app/dicelabs/issue/DIC-3166) and [DIC-3167](https://linear.app/dicelabs/issue/DIC-3167) carry them to prod, and WordPress then gets dedupe hits.

## Decision

Add `manage.py local_backfill`, run on docker-compose with prod's release tag.

- **A frozen manifest.** A CSV with no header row and four columns, always in this order: `sequence`, `key`, `external_id`, `content_hash` (leave a cell empty for no value). The whole file is checked before anything is stored, and no two rows may share a sequence, key or external ID. Its SHA-256 identifies it. Loading it makes one `BackfillRow` per row, all or nothing, for one service account. A changed file is a different manifest and never mixes into the old one's rows. If a row has a `content_hash`, the file must match it or the row fails before anything is stored.
- **The local database is the cursor.** Each run takes the next not-done rows in `sequence` order, up to `--limit`, and stops after the current file once `--stop-at` has passed. A restart picks up where it stopped.
- **The existing pipeline does the work.** Each file goes through `RemediationService.get_or_create_from_upload`, then `process_remediation` called directly. A killed file stays `running` and is finished by the next run ([ADR 0019](0019-idempotent-pipeline-steps.md)); a finished file is a dedupe hit.
- **One run at a time**, enforced with a Postgres advisory lock. A second run exits with code 2; a killed run releases the lock by itself. A run also refuses to start while the task queue has work waiting, since a worker could be running the same jobs.
- **Read-only sources.** An S3/R2 bucket (its own read-only key, set in the environment) or a local folder. The folder reader refuses any path outside its folder. A zip waits for the portal bulk upload (DIC-3183).
- **Failures don't block.** An unreadable file marks its row `failed` and the run goes on. `--retry-failed` tries those again. A job that ends `noncompliant` or `error` is a finished result, so its row is `done`.

## Consequences

- Needs a new table, `BackfillRow`.
- The run must connect straight to Postgres. The advisory lock lives as long as its database session, so a connection pooler in transaction mode would silently drop it.
- The local service account must match prod's before an import is possible; that is settled in DIC-3166/3167.
- The key for the source bucket is its own key, used for this job only, and needs a rotation ticket.
- The one-click overnight shortcut ([DIC-3169](https://linear.app/dicelabs/issue/DIC-3169)) can build on the exit codes and the plain-English summary. It waits for the 20-file rehearsal.
