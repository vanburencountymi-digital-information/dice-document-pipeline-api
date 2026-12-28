# 52. Turn scanned pages upright before OCR

## Status

Accepted. Amends [ADR 0003](0003-pipeline-steps-and-branching.md).

## Context

A sideways or upside-down scan comes out of OCR as nonsense, and nothing flags it: the job still finishes ([DIC-3514](https://linear.app/dicelabs/issue/DIC-3514)).

## Decision

- A new step, `page_orientation`, runs after precheck and before OCR. `RUN_PAGE_ORIENTATION` turns it on.
- It checks only pages that have a picture and no text. Tesseract says which way up each one is.
- It turns a page only when Tesseract is confident (2.0 or more). Only the page's rotation setting changes; the scan is not redrawn.
- A completed step with a new output file means pages were turned. Which pages is only in the worker log.
- If the step fails, OCR runs on the file as it was.

In a test on 32 pages, each turned four ways, Tesseract was right every time. These were clean pictures of pages, not real scans.

## Consequences

- The app and worker images include Tesseract (about 70 MB more), and each scanned page takes about 1.5 seconds longer.
- Needs a migration (a new step name).
- On a turned page, the hidden text runs across the page, so selecting text with a mouse does not line up.
- Not covered: scans that already carry a text layer, and tilted or low-resolution scans.
