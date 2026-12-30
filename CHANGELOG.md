# CHANGELOG

<!-- version list -->

## v5.22.1 (2026-12-30)

### Bug Fixes

- Upgrade dependencies with open Dependabot alerts (DIC-3506)
  ([#67](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/67),
  [`83ee9fb`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/83ee9fb1372758c0e63db90b03cbea3e460c50ca))


## v5.22.0 (2026-12-29)

### Features

- Fix missing and wrong alt text, and reuse it for repeated images (DIC-3565)
  ([#66](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/66),
  [`6b8b2a4`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/6b8b2a4b172139e9a5937e78198010b4b12b8217))


## v5.21.0 (2026-12-28)

### Features

- Turn sideways and upside-down scans upright before OCR (DIC-3514)
  ([#65](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/65),
  [`a4f37bc`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a4f37bc48aae4b1dc62f73ee8ed42f1a9547f2cd))

### Refactoring

- Share the rewrite and failure handling between pipeline steps (DIC-3514)
  ([#65](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/65),
  [`a4f37bc`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a4f37bc48aae4b1dc62f73ee8ed42f1a9547f2cd))


## v5.20.0 (2026-12-23)

### Documentation

- ADR 0051 for the content check (DIC-3175)
  ([#64](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/64),
  [`2add5c3`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/2add5c3b3d5fa5e3b31feef31e481bc373b38ee4))

### Features

- Replace the heuristic score with a vague link content check (DIC-3175)
  ([#64](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/64),
  [`2add5c3`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/2add5c3b3d5fa5e3b31feef31e481bc373b38ee4))


## v5.19.1 (2026-12-23)

### Bug Fixes

- Upgrade Django to 6.0.11 and certifi to 2026.10.18 (DIC-3507, DIC-3508)
  ([#63](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/63),
  [`543b721`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/543b7211b353437c35782ae3d5243a331f3aed16))


## v5.19.0 (2026-12-23)

### Features

- Match the export zip's account on name and organization, not id (DIC-3498)
  ([#62](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/62),
  [`ad02cb6`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/ad02cb687c89c65070babaf0599ccd47ee1a16f3))

### Testing

- Use the real clock when reading a real export
  ([#62](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/62),
  [`ad02cb6`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/ad02cb687c89c65070babaf0599ccd47ee1a16f3))


## v5.18.0 (2026-12-22)

### Features

- ADR 0048 and Remediation.source for bulk import (DIC-3167)
  ([#61](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/61),
  [`46469a5`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/46469a5fc7a3a5a0afb842d1af7f060da01f8e7f))

- Bundle validator and serializers for bulk import, rename backfill command (DIC-3167)
  ([#61](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/61),
  [`46469a5`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/46469a5fc7a3a5a0afb842d1af7f060da01f8e7f))

- Import_backfilled_remediations_from_zip command and admin guide (DIC-3167)
  ([#61](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/61),
  [`46469a5`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/46469a5fc7a3a5a0afb842d1af7f060da01f8e7f))

- Import_backfilled_remediations_from_zip loads an export zip as finished jobs (DIC-3167)
  ([#61](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/61),
  [`46469a5`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/46469a5fc7a3a5a0afb842d1af7f060da01f8e7f))

- ImportBundleService loads an export zip as finished jobs (DIC-3167)
  ([#61](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/61),
  [`46469a5`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/46469a5fc7a3a5a0afb842d1af7f060da01f8e7f))

### Refactoring

- Rename export_backfilled_remediations to export_backfilled_remediations_to_zip (DIC-3167)
  ([#61](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/61),
  [`46469a5`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/46469a5fc7a3a5a0afb842d1af7f060da01f8e7f))


## v5.17.0 (2026-12-22)

### Features

- Export_backfilled_remediations command writes a zip bundle (DIC-3166)
  ([#60](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/60),
  [`7b3485e`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/7b3485e53f14c9eb96b1325be3423c5610dcfe82))


## v5.16.0 (2026-12-22)

### Chores

- Make `make migrate` build the image first
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

### Features

- Add BackfillRow model and ADR 0046 for the local backfill (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

- Add file readers for the local backfill: local folder and S3 (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

- Add the local_backfill command and admin guide section (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

- Add the manifest parser, run lock and BackfillService (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

- Local_backfill command for running the pipeline over a manifest (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

### Refactoring

- Apply second-round review fixes to the local backfill (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

- Share the OCR readiness wait between run_queued_tasks and local_backfill
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))

- Wait for OCR inside the backfill lock and tidy the command (DIC-3165)
  ([#59](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/59),
  [`b661d7f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b661d7f2c1086e937ae834115047595a4dcea5f5))


## v5.15.1 (2026-12-17)

### Bug Fixes

- Download the Accessure jar without ADD --checksum (DIC-3347)
  ([#58](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/58),
  [`18b4928`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/18b4928039c5f29727c68fb45c8a343de7e848c7))


## v5.15.0 (2026-12-16)

### Features

- Move to standard opendataloader-pdf and docling releases, adopt Accessure (DIC-3347)
  ([#57](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/57),
  [`ae6f72d`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/ae6f72d4406207dacff82717777fe288845cc16c))


## v5.14.1 (2026-12-09)

### Bug Fixes

- Give the dedupe_only 404 a stable code (DIC-3164, DIC-2312)
  ([#56](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/56),
  [`9f9dcab`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/9f9dcabfb8953718bf5e8266d4f562d90c57bb49))


## v5.14.0 (2026-12-08)

### Documentation

- Say dedupe_only never queues a remediation job (DIC-3164)
  ([#55](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/55),
  [`e7ad8c2`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/e7ad8c24bc0c765a1e3af976a7426fab2d35c1b1))

### Features

- Add dedupe_only submit flag that never creates a job (DIC-3164)
  ([#55](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/55),
  [`e7ad8c2`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/e7ad8c24bc0c765a1e3af976a7426fab2d35c1b1))


## v5.13.1 (2026-12-01)

### Bug Fixes

- Build the opendataloader-pdf jar from upstream's merge of #669 (DIC-2408)
  ([#54](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/54),
  [`aae5163`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/aae5163cfc900758ffb9e9127ae7f8ac8d4f1192))


## v5.13.0 (2026-11-25)

### Chores

- Pin opendataloader-pdf to PR #669 (2.5.21) and re-record quality baselines (DIC-2484)
  ([#53](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/53),
  [`a28e221`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a28e221f3d75359b0434dacd4fcec012341d9964))

### Features

- Recover ToUnicode for subsetted Calibri by matching outlines to Carlito (DIC-2484)
  ([#53](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/53),
  [`a28e221`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a28e221f3d75359b0434dacd4fcec012341d9964))

### Refactoring

- Pass the Carlito font folder into outline_match instead of reading Django settings (DIC-2484)
  ([#53](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/53),
  [`a28e221`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a28e221f3d75359b0434dacd4fcec012341d9964))

- Split remediation/services.py into a services/ package
  ([#52](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/52),
  [`beaad50`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/beaad50f9f4f60f5dabe43555b1e38b769ee6fa3))


## v5.12.0 (2026-11-23)

### Documentation

- Add ADR 0044 for noncompliant remediation warnings (DIC-2230)
  ([#51](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/51),
  [`36a9924`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/36a9924fa8f171839296483f537481865ecca28b))

### Features

- Sentry warning for noncompliant remediations (DIC-2230)
  ([#51](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/51),
  [`36a9924`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/36a9924fa8f171839296483f537481865ecca28b))

### Refactoring

- Add FailedRule.rule_id and structured Sentry warnings (DIC-2230)
  ([#51](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/51),
  [`36a9924`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/36a9924fa8f171839296483f537481865ecca28b))


## v5.11.0 (2026-11-12)

### Documentation

- Add graphify skill
  ([#49](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/49),
  [`7297105`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/729710583589f1d07564f766fb2945d65911c1fc))

### Features

- Raise OCR to 6 vCPU / 24Gi and match prod worker to staging (DIC-2480)
  ([#50](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/50),
  [`34bd5f3`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/34bd5f332c26c6fc04dfdf75830dad9cb20c178e))

### Testing

- Add PDF quality and OCR-reading regression checks (DIC-2629)
  ([#48](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/48),
  [`227e10a`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/227e10acd8eab86b7eacd1a175be94c5c3f38c9c))

- Add PDF quality report and compare commands with tests
  ([#48](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/48),
  [`227e10a`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/227e10acd8eab86b7eacd1a175be94c5c3f38c9c))


## v5.10.0 (2026-10-27)

### Features

- Protect /admin/ with Cloudflare Access (DIC-2347)
  ([#47](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/47),
  [`4db4bc2`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/4db4bc21f3499eef7008e11c055d9c70e328a3b5))


## v5.9.0 (2026-10-26)

### Bug Fixes

- Add rate limits characteristics
  ([#46](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/46),
  [`f8becd6`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/f8becd6bd77bf298380ed8ff34ad1e8d01b8dde3))

### Features

- Add Cloudflare WAF and /api/ rate limit (DIC-2346)
  ([#46](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/46),
  [`f8becd6`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/f8becd6bd77bf298380ed8ff34ad1e8d01b8dde3))


## v5.8.0 (2026-10-26)

### Features

- Route prod through a Cloudflare Worker (DIC-2344)
  ([#45](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/45),
  [`074fa90`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/074fa9001b53d45591e99809d5faf64a6895f18a))


## v5.7.3 (2026-10-26)

### Bug Fixes

- Final terraform cleanup
  ([#44](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/44),
  [`5cdd6ab`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/5cdd6ab442a5290afcf95e00bc05c40c2a8655d8))

- Tweak terraform
  ([#44](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/44),
  [`5cdd6ab`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/5cdd6ab442a5290afcf95e00bc05c40c2a8655d8))

### Documentation

- Update documents about `dice-app`: `revision`
  ([#44](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/44),
  [`5cdd6ab`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/5cdd6ab442a5290afcf95e00bc05c40c2a8655d8))


## v5.7.2 (2026-10-26)

### Bug Fixes

- Template[0] revision not ignored
  ([#43](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/43),
  [`8254fa4`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/8254fa41e0125b2a43d1091afd593d3e7923860e))


## v5.7.1 (2026-10-26)

### Bug Fixes

- Update staging app url
  ([#42](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/42),
  [`3d3f672`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/3d3f672964765b1026476a15690ab3676796d73d))


## v5.7.0 (2026-10-26)

### Bug Fixes

- Add terraform deployment for staging
  ([#41](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/41),
  [`b6ee251`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b6ee2510291ff7f0f9fabf72ceaed727f7c618fc))

- Move terraform prod into a shared module
  ([#41](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/41),
  [`b6ee251`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b6ee2510291ff7f0f9fabf72ceaed727f7c618fc))

### Features

- Add terraform deployment for staging
  ([#41](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/41),
  [`b6ee251`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b6ee2510291ff7f0f9fabf72ceaed727f7c618fc))


## v5.6.1 (2026-10-26)

### Bug Fixes

- Ignore disallowed host errors from sentry
  ([#40](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/40),
  [`e0ebf56`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/e0ebf564d5e4836568189a431b27c734d8f4d992))


## v5.6.0 (2026-10-26)

### Bug Fixes

- Update claude.md to not create migrations
  ([#39](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/39),
  [`c3be8cd`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/c3be8cdc2d96b7c3b5943fe5abb87041eec7c3ea))

### Features

- Add nightly database backup to R2 (DIC-2540)
  ([#39](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/39),
  [`c3be8cd`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/c3be8cdc2d96b7c3b5943fe5abb87041eec7c3ea))

### Refactoring

- Tidy the nightly backup after review (DIC-2540)
  ([#39](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/39),
  [`c3be8cd`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/c3be8cdc2d96b7c3b5943fe5abb87041eec7c3ea))


## v5.5.1 (2026-10-23)

### Bug Fixes

- Keep run_ocr warning from running in services that don't use the OCR container
  ([#38](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/38),
  [`b5a4bb0`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b5a4bb0ba43d87f481191990e8e2c259a53887bb))


## v5.5.0 (2026-10-23)

### Documentation

- Switch prod infrastructure setup to OpenTofu and fix first apply (DIC-2330)
  ([#36](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/36),
  [`fd82329`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/fd8232916035a8078f86422c3532aafa31455a76))

### Features

- Add a deploy script to promote staging to prod
  ([#37](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/37),
  [`925d37d`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/925d37dec8eb01fe5b090984ab205b5370389903))


## v5.4.0 (2026-10-23)

### Features

- Add unauthenticated /ping/ endpoint (DIC-2325)
  ([#35](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/35),
  [`cc7f794`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/cc7f794c70daa6f7a92c3e11bf0b03cd74068b8c))


## v5.3.0 (2026-10-23)

### Features

- Add origin lock so run.app URL can't bypass Cloudflare (DIC-2324)
  ([#34](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/34),
  [`95f1b88`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/95f1b88f4dd140e6d82356cdff0ea2d087cc6b1c))

- Log rejected origin-lock requests and warn when the secret is unset (DIC-2324)
  ([#34](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/34),
  [`95f1b88`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/95f1b88f4dd140e6d82356cdff0ea2d087cc6b1c))


## v5.2.0 (2026-10-23)

### Features

- Warn at startup about misconfigured settings (DIC-2321)
  ([#33](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/33),
  [`b7d7df0`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b7d7df0e62813e3cddc3d1b141e7255a496a583c))


## v5.1.0 (2026-10-23)

### Features

- Add HTTPS security settings and check --deploy in CI (DIC-2320)
  ([#32](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/32),
  [`7537000`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/75370002b700389eadf79ebd96afdff05e41eb19))


## v5.0.0 (2026-10-22)

### Bug Fixes

- Validate limit values from admin panel before saving
  ([#31](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/31),
  [`6a6e137`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/6a6e13703155540cf23133f51289477248ad4184))

### Features

- Add API throttling (per-account limits, failed-login lockout, per-IP backstop)
  ([#31](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/31),
  [`6a6e137`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/6a6e13703155540cf23133f51289477248ad4184))

### Breaking Changes

- GET /api/status/ is removed; callers read their limits from the X-RateLimit-* response headers
  instead.


## v4.6.0 (2026-10-22)

### Documentation

- Add plain-English admin guide; test Organization admin
  ([#29](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/29),
  [`1450fba`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/1450fba5d4f06affcd0f18c368c6c70832a2b1ea))

- Add worker test steps, IAM and scheduler checks to staging guide
  ([#30](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/30),
  [`9a0d8a9`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/9a0d8a930cfa14be63d397e74d5b587692a5cb16))

- Restructure staging deploy guide as a Terraform starting point
  ([#30](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/30),
  [`9a0d8a9`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/9a0d8a930cfa14be63d397e74d5b587692a5cb16))

### Features

- Add draft Terraform for the production Google Cloud setup
  ([#30](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/30),
  [`9a0d8a9`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/9a0d8a930cfa14be63d397e74d5b587692a5cb16))


## v4.5.1 (2026-10-15)

### Bug Fixes

- Retry DB writes after a dropped connection during long pipeline steps (DIC-2416)
  ([#28](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/28),
  [`44f3704`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/44f37047a9d2566adb46db0d7bd0f27e90657d58))

- Retry DB writes after a dropped connection during long pipeline …
  ([#28](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/28),
  [`44f3704`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/44f37047a9d2566adb46db0d7bd0f27e90657d58))


## v4.5.0 (2026-10-15)

### Documentation

- Update staging-deploy docs to reflect neon
  ([#26](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/26),
  [`96cfe2f`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/96cfe2fc188ab1fa203ccdb11d4f952a8c28946c))

### Features

- Add per-account rate limiting with admin-adjustable tiers
  ([#27](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/27),
  [`c909273`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/c9092731541709ca078a6addc427007b314939ec))


## v4.4.1 (2026-10-14)

### Bug Fixes

- Add CONN_HEALTH_CHECKS for Neon
  ([#25](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/25),
  [`27998c0`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/27998c0546d1f8f79e6a0fb015f41cd12d8431e2))


## v4.4.0 (2026-10-14)

### Features

- Named tokens and token + webhooks secret management in admin
  ([#24](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/24),
  [`04f7e55`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/04f7e559b589fd2e263fe5640568be769cd29923))


## v4.3.0 (2026-10-14)

### Features

- Add Organization and Service Account Creation to Admin Panel
  ([#23](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/23),
  [`6d334eb`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/6d334eb95ca2fa4cca55f1da399fd8a1c93b564a))


## v4.2.0 (2026-10-06)

### Features

- Allow document download to return files
  ([`6ccc7fb`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/6ccc7fb4ccf52a6f34d7bde3a201333af2d2a947))


## v4.1.1 (2026-10-06)

### Bug Fixes

- Filepicker was not working in test tool
  ([`4a761a6`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/4a761a6c325fa4f033661719fcf87fcd34abac87))


## v4.1.0 (2026-10-06)

### Features

- Add DRF Spectacular to create an easy docs + test endpoint
  ([`d860ccf`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/d860ccf3a2a46c0fbe15ddfd950e145a2dc831b8))


## v4.0.0 (2026-09-29)

### Features

- Split JobStatus into compliant/noncompliant/error/skipped
  ([#19](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/19),
  [`e916aa0`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/e916aa05bf42164a2d5521b48b13c2a72315348c))

### Breaking Changes

- The `status` values "complete" and "failed" no longer exist; consumers must handle "compliant",
  "noncompliant", "error" and "skipped".


## v3.3.0 (2026-09-28)

### Features

- Add pipeline version to webhook payloads
  ([`a8c3697`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a8c3697e08486a379d9622f54278c6372148c359))


## v3.2.0 (2026-09-28)

### Features

- Expose pipeline_version in RemediationSerializer
  ([`dddd6bf`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/dddd6bf6e37d1b68ce68c5203aa38517b392acef))


## v3.1.0 (2026-09-25)

### Features

- **CI/CD**: Setup automatic deploys on cloud run
  ([`9989ed4`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/9989ed4091335a8db10c571e6ce2329c586557c0))


## v3.0.0 (2026-09-25)

### Features

- Add deployable image with gunicorn and whitenoise
  ([`65c7735`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/65c7735a135448ba543830643c8749a3d210d8ed))


## v2.3.1 (2026-09-23)

### Bug Fixes

- Bump sqlparse from 0.5.5 to 0.6.0
  ([#11](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/11),
  [`bcb591e`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/bcb591e2c275c3ff4b288522cadfd64b3b63c1b1))


## v2.3.0 (2026-09-23)

### Bug Fixes

- Copy block needs to own files to be able to run inside of container
  ([`f8f2193`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/f8f2193e888638cbc24eaf2c200f1ff50b24c44a))

### Features

- Add true workers and task queues via django-tasks-db
  ([`5fa61b8`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/5fa61b811c28c1eb995c5702b8f9fdf0d848dffe))

- Make pipeline steps idempotent for task redelivery
  ([`d902515`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/d902515c33bb045d6f09487e939de96446d58f5b))

### Testing

- Add Django test battery to CI/CD for PRs targeting main
  ([`5f464d4`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/5f464d4b94fc5ef9548d7ffb8d3caed79011cb49))


## v2.2.0 (2026-09-22)

### Features

- Add live OCR optional test battery for regressions testing
  ([#12](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/12),
  [`0f219e3`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/0f219e31eaee7f5ecc9e32c5f82fabd78c208553))

- OCR regressions test battery
  ([#12](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/12),
  [`0f219e3`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/0f219e31eaee7f5ecc9e32c5f82fabd78c208553))

- Update OCR regression diffs to include human-readable, colored diff history
  ([#12](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/pull/12),
  [`0f219e3`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/0f219e31eaee7f5ecc9e32c5f82fabd78c208553))


## v2.1.0 (2026-09-21)

### Bug Fixes

- Gh releases should authenticate via short-lived app token
  ([`0c3e288`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/0c3e288de8a4d89eec1ba020c3c352783784f885))

- Missing file from sentry release
  ([`908745b`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/908745b64860d55bba860237e758d72cac623be8))

- Update release.yml to work with Private GH App for semantic release package / ruleset
  ([`92d62cf`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/92d62cf88560be55db28c2dcc108a8e21514ebe5))

### Chores

- Add omitted field from RemediationSerializer test
  ([`ca6ecd0`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/ca6ecd04452a42dc1209383022f145ab1d5b498e))

- Add testing settings
  ([`a7af55b`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/a7af55bc50b05fabf881c0658efc6e7a4cb75ba1))

### Continuous Integration

- Fix semantic release token error
  ([`834dde8`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/834dde8f63f94fe227bc91e3f1dc3e86dea229db))

### Features

- Add sentry_sdk for error monitoring
  ([`4a14f59`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/4a14f599d9daba301e739cd454d6d87d221c01f3))

- Swap FileSystem storage for S3 compatible bucket storage
  ([`6ceaead`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/6ceaead88b783cb261f60d2aa4c00c3098f911f8))


## v2.0.0 (2026-09-17)

### Chores

- Simplify making migrations
  ([`e15e5d8`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/e15e5d82b48492ad40dee48abee30f22c363b8ac))

### Features

- Switch to django-rest-knox for auth tokens and drop support for DRF plaintext tokens
  ([`862e8e8`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/862e8e853199f2ac01d8ec41422d7cbb36cc8f85))

### Breaking Changes

- Any issued plaintext tokens will be immediately invalidated. Issue new tokens via django-admin or
  shell. See ADR-0016 for justification


## v1.5.0 (2026-09-16)

### Features

- Add webhook support to notify callers when remediation is complete
  ([`b52a881`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/b52a88184fd99d4f295c045117e12bf249d120c4))


## v1.4.1 (2026-09-16)

### Bug Fixes

- Add a webhook secret to service accounts
  ([`f4b0533`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/f4b0533c8967420e8a087929498d5f5a0c516bf0))


## v1.4.0 (2026-09-16)

### Features

- Add an endpoint for users to fetch remediated documents from the server
  ([`c450965`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/c4509654336f1f7ca884c9def5b81a6c332804c1))


## v1.3.0 (2026-09-16)

### Features

- Add final output uri to Remediation model
  ([`aede6a4`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/aede6a4828c83513d9e6090eb7d3858cf3db5ffe))


## v1.2.0 (2026-09-16)

### Features

- Add versioned retry for failed remediations
  ([`33a2961`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/33a2961b184ec0e438a14310d5d9ac9b3f64e480))


## v1.1.0 (2026-09-16)

### Features

- Continue the remediation pipeline past a failed step
  ([`957b1eb`](https://github.com/vanburencountymi-digital-information/dice-document-pipeline-api/commit/957b1ebb0608c97fcece9d889e7fa7783da2137e))


## v1.0.0 (2026-09-16)

- Initial Release
