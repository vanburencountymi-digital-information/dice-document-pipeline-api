# 54. Cache alt text for repeated images

## Status

Accepted. Amends [ADR 0005](0005-alt-text-engine.md).

## Context

The same seals, logos and bullets appear across many files. Each one is a paid Claude call every time.

## Decision

Save Claude's answer in the database, keyed on the account, a hash of the image, and the model and prompt. Look there before calling.

Send Claude only the image and the instructions, not the file name or page number. The same image then always means the same question, and one document's details can't turn up in another's.

Still keep each account's answers to itself.

Don't save failed or cut-off replies, or answers about a whole-page render.

## Consequences

- Repeated images cost one call per account, and are described the same way each time.
- A wrong answer is reused, including when a document is resubmitted, until someone deletes it in the admin.
- Changing the model or prompt starts fresh. Old rows stay.
- Answers stay after their documents are deleted. They go when the account is deleted.
