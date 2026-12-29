# 55. List images that still have no description

## Status

Accepted. Amends [ADR 0051](0051-content-check-replaces-heuristic-score.md).

## Context

An image can end up without a description: Claude gave no complete reply, the document has too many images, or the alt text step failed. The job still finished, and only the logs said so. veraPDF passes such a file, because the tagging engine's placeholder `image 4` counts as a description to it.

## Decision

The content check also lists tagged images with no description, or only the placeholder, with how many and on which pages. An image of text that carries the text (`/ActualText`) needs none, so it is neither listed nor sent to Claude. It looks at the finished file, whatever the reason the description is missing.

The admin page for a job shows the content check's review items.

## Consequences

- When the content check is off, or failed, the admin says "Not checked".
- Jobs checked before this change have no such list.
- With alt text off, every tagged image is listed.
- The job's status does not change.
- The list is not in the API, so WordPress plugin users do not see it.
