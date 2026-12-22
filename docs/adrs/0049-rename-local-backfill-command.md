# 49. Rename `local_backfill` to `remediate_manifest_pdfs_local`

## Status

Accepted. Amends [ADR 0046](0046-local-backfill-command.md).

## Context

`local_backfill` did not say what it does: "backfill" is both a noun and a verb, and there was no action in the name. The export and import commands start with a verb. A Cloud Run job that works through a manifest is planned, so the name also needs to say that this one runs on the computer it is typed on.

## Decision

- The command is now `manage.py remediate_manifest_pdfs_local`. Its options, exit codes and behaviour are unchanged ([ADR 0046](0046-local-backfill-command.md) still describes them).
- Wherever ADR 0046 or [ADR 0047](0047-export-backfilled-remediations.md) says `local_backfill`, read `remediate_manifest_pdfs_local`.

## Consequences

- Anyone with the old command in a script, a note or a shell history must change it. The old name stops working.
- The backfill lock's message now names the new command.
