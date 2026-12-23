# 51. A content check replaces the heuristic score

## Status

Accepted. Amends [ADR 0047](0047-export-backfilled-remediations.md) and [ADR 0048](0048-import-backfilled-remediations.md).

## Context

The pipeline gave each PDF a 0-100 score and a letter grade. Apart from being copied between databases by the export and import, only one report command read them. Most of its checks repeated veraPDF, which is stricter, and some did not work: the color contrast item was added to every document without checking anything. We aim for WCAG 2.1 AA ([DIC-3175](https://linear.app/dicelabs/issue/DIC-3175)).

## Decision

- The step keeps only what veraPDF cannot judge: **vague link text**, such as "click here". There is no score or grade.
- It is now the **content check** (`content_check`). It saves a list of items for a person to review and never stops the pipeline. A PDF it cannot open records the step as failed.
- `RUN_CONTENT_CHECK` turns it on. The old `RUN_SCORING` still works; either one set to `True` turns it on.
- **Export zips are format version 2.** Each entry has `content_check` (`manual_review_items`, `created_at`) in place of `score`. Version 1 zips are refused.

Gaps have their own tickets: image-only pages (DIC-3514), untagged headings (DIC-3515), color contrast (DIC-3516) and fake lists (DIC-2292).

## Consequences

- Migration `0017` deletes the old scores and review items.
- Older step results keep the name `scoring`. They are history only, and the import refuses them. The export already stops on results from an older release, so they should not reach it.
- Deploy with the worker paused: an old worker cannot write to the dropped table.
- A `compliant` result means veraPDF passed. It does not mean the document meets all of WCAG 2.1 AA.
