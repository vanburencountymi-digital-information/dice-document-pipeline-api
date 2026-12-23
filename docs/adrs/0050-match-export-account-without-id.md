# 50. Match the export zip's account on name and organization, not id

## Status

Accepted. Amends [ADR 0047](0047-export-backfilled-remediations.md) and [ADR 0048](0048-import-backfilled-remediations.md).

## Context

The import refused a zip unless the target account's id, name and organization all matched. Each database gives out its own ids and the admin cannot set one, so a local account could not be made to carry the id of the real account on staging or prod. Doing it by hand risks clashing with other ids.

## Decision

- The import compares the zip's **name and organization** with the target account. Organization names are unique, and an account name is unique within its organization, so the two already point at one account.
- The id is no longer compared. The import never used it: rows and files are written under the account given with `--service-account`.
- The manifest still records the id, and the format does not change.
- Wherever ADR 0047 or ADR 0048 says "id, name and organization", read "name and organization".

## Consequences

- A zip made for a local account loads into the real account whatever the ids are.
- A zip for another name or organization is still refused, with a message that names both accounts.
- Two accounts with the same name and organization cannot exist, so no wrong match is possible.
