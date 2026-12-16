# 45. Standard releases, with Accessure for tagging

## Status

Accepted. Replaces [ADR 0010](0010-fix-opendataloader-hybrid-tagging-upstream.md)'s forked build.

## Context

We ran our own builds of `opendataloader-pdf` and Docling to carry fixes. Keeping them up to date cost more each time, and production still hid table data and footnotes from screen readers. `opendataloader-pdf` 2.6.0 removed tagged PDF output; it moved to a separate project, Accessure.

## Decision

Use standard releases: `opendataloader-pdf` 2.6.0, Docling 2.159.0 and the Accessure 1.0.1 jar (Apache 2.0, from GitHub Releases, checked by SHA-256). The jar replaces the one inside the Python package.

## Consequences

- On 17 test slices, text hidden from screen readers fell from 7,200 characters to 2,270.
- Known losses: DIC-3409 (lists hidden), DIC-3410 (garbled form text), DIC-3411 (headings), DIC-3412 (table rows share cells), DIC-3188 (a lost table and a split list). DIC-3212 is not fixed.
- Accessure is new (1.0.0 came out 2026-12-16).
- Test baselines were re-recorded from this build on 2026-12-16, so they include the known losses.
