# 53. Mark decorative images as artifacts

## Status

Accepted. Amends [ADR 0005](0005-alt-text-engine.md).

## Context

Some images carry no information: bullets, rules, borders. We skipped any under 60×60 pixels, and Claude answers "Decorative image" for others. Neither worked: skipped ones kept the OCR tool's placeholder `image N`, and Claude's answer was written as the description. Screen readers read both aloud. veraPDF does not object to either.

PDF/UA says such content should be marked as an "artifact", which screen readers skip.

## Decision

Ask Claude about every image, however small: size alone can't tell a bullet from a ticked checkbox. Ask once for each distinct image in a document.

A figure Claude calls decorative is removed from the tag tree, and what it draws is marked as an artifact.

Only do this when the figure plainly draws one image and nothing else, is not inside other tagged content, and sits directly under a document or section (not, say, a link). Otherwise leave it tagged.

## Consequences

- Screen readers skip these images. The page looks the same.
- More Claude calls, though repeated images cost one. On one real file, 506 tiny figures were 5 distinct images.
- At most 500 distinct images per document are asked about, to bound the cost. Figures beyond that are left as they were.
- A wrong "decorative" answer hides an image from screen readers.
- Figures we leave tagged may still have the placeholder.
