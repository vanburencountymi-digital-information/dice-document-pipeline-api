# 49. Rename the backfill commands

## Status

Accepted. Amends [ADR 0046](0046-local-backfill-command.md) and [ADR 0047](0047-export-backfilled-remediations.md).

## Context

`local_backfill` did not say what it does: "backfill" is both a noun and a verb, and there was no action in the name. The export and import commands start with a verb. A Cloud Run job that works through a manifest is planned, so the name also needs to say that this one runs on the computer it is typed on.

## Decision

- `local_backfill` is now `manage.py remediate_manifest_pdfs_local`. Its options, exit codes and behaviour are unchanged ([ADR 0046](0046-local-backfill-command.md) still describes them).
- `export_backfilled_remediations` is now `manage.py export_backfilled_remediations_to_zip`: the name says where the results go. Its options, exit codes and behaviour are unchanged ([ADR 0047](0047-export-backfilled-remediations.md) still describes them).
- The import command is named `import_backfilled_remediations_from_zip` from the start ([ADR 0048](0048-import-backfilled-remediations.md)), to match the export: both say the zip is the other end.
- Wherever ADR 0046 or ADR 0047 says `local_backfill` or `export_backfilled_remediations`, read the new name.

## Consequences

- Anyone with the old command in a script, a note or a shell history must change it. The old name stops working.
- The backfill lock's message names the new commands.
