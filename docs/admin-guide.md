# Admin guide: organizations and accounts

For anyone who runs the pipeline. No coding or terminal needed. Log in at `APP_URL/admin/`.

An **organization** is a customer. A **service account** is one connection to the API (e.g. one website). Each account has one or more **tokens**, which work like passwords.

## Add an organization and an account

1. **Organizations** → **Add**. Enter a name. Save.
2. **Service accounts** → **Add**.
3. Pick the organization. Enter a name for the account (e.g. `wordpress-prod`) and a name for its first token (e.g. `first-token`).
4. Save. The token appears at the top of the page, **only this once**. Copy it now and send it to the customer through a safe channel.

New accounts start with the default limits (10 documents at once, 100 submissions a day). Change them on the account's page if needed.

## Lost a token, or need another

Open the account → **Issue a new token** (top right). Older tokens keep working.

To switch a token off: **Service account tokens** → tick it → delete. Whoever uses that token stops working straight away.

## Webhook secret

Open the account to see it. **Regenerate webhook secret** (top right) makes a new one. Whoever checks our webhooks must be updated, or their checks will fail.

## Change an account's limits

Open the account and edit:

- **Maximum submissions allowed at once, queued and working**: documents waiting or being worked on.
- **Submission limit per time period** and **Time period**: e.g. 100 per day.
- **Service Account has no limits**: skips both. Use only for large one-off jobs. Untick it to go back to the saved numbers.

Leaving a number blank does not mean "no limits". Tick the box. A number of **0** blocks all submissions.

## Backfill account

A backfill sends a whole website's old documents at once, so it gets its own account.

1. Add the organization (if it's new), then add an account named for the job (e.g. `backfill`), as above.
2. Open the account. Either raise its limits, or tick **Service Account has no limits**.
3. Set the backfill runner's own "in flight" cap at or below the account's **Maximum submissions allowed at once**. If the runner's cap is higher, the account will turn away its extra documents.
4. When the backfill is finished, delete the account or untick **no limits**.

More: [ADR 0030](adrs/0030-per-account-limits.md).

## Local backfill (needs a terminal)

Sends old PDFs through the pipeline on one computer, a batch at a time. It reads a **manifest** (a CSV file) and remembers what is done, so you can run it again and it carries on. Background: [ADR 0046](adrs/0046-local-backfill-command.md).

**Before you start**
1. Stop the worker (`docker compose stop worker`). A running worker and this command would work on the same files.
2. Make sure `DATABASE_URL` points straight at Postgres, not through a connection pooler. The pooler would drop the lock that keeps two runs apart.
3. Create a backfill account (see above) and note its id.
4. To read from a bucket, set `BACKFILL_S3_BUCKET_NAME`, `BACKFILL_S3_ENDPOINT_URL`, `BACKFILL_S3_ACCESS_KEY` and `BACKFILL_S3_SECRET_KEY` in the environment (a read-only key). To read from a folder, use `--folder`.
5. Set `BACKFILL_TIME_ZONE` (e.g. `America/Detroit`) if you use `--stop-at`. Otherwise "06:30" means 06:30 UTC.

**Limits:** the account's own limits (see above) do not apply to this command. It sends files one at a time, in order.

**The manifest:** no header row, four columns: `sequence,key,external_id,content_hash`. The last two may be empty. The file is checked whole; one bad row rejects it. Don't edit it after the first run, and don't re-save it in Excel: any change to the file's bytes counts as a new manifest, and its files would be counted twice.

**Run it**

```
python manage.py remediate_manifest_pdfs_local --manifest manifest.csv --service-account 3 --folder /pdfs --limit 20
```

| Option | Meaning |
|---|---|
| `--folder DIR` or `--s3` | Where the PDFs are. One is required. |
| `--limit N` | Process at most N files. |
| `--stop-at 06:30` | Don't start a new file after this time. A file already started finishes. |
| `--retry-failed` | Also try files that failed before. They are skipped otherwise. |
| `--dry-run` | List the files the next run would take. Changes nothing. |

At the end it prints how many files are done, failed and left, why it stopped, and which files failed and why.

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | Fine, including "nothing left to do". |
| 1 | A file failed, or something you typed was wrong. Read the message. |
| 2 | Another run is going, or the worker has jobs waiting. Wait or stop it, then run again. (A missing required option also exits 2, with a usage message.) |

A file that finishes as non-compliant or with an error counts as done. It is a result, not a failure to run.

## Exporting results (needs a terminal)

Copies one account's finished results out of the computer that ran the backfill, into one zip file. A later step loads that file into staging or prod. Background: [ADR 0047](adrs/0047-export-backfilled-remediations.md).

```
python manage.py export_backfilled_remediations_to_zip --service-account 3 --output /exports/county-a.zip
```

- `--output` must be a new file name. Nothing is ever overwritten.
- The zip holds `manifest.json` and each original and final PDF. It includes results that are non-compliant or ended in an error.
- Treat the file as private: it holds the PDFs, and the error messages in it can mention file paths or server names.
- Files still waiting or running are left out, and listed when it finishes. Finish the backfill first.
- Every result must come from the same release. If not, it stops and says which releases it found. Run the backfill again on one release.
- Stop the worker first (`docker compose stop worker`), as for the backfill. The zip is a copy of what was finished when you ran it.
- It can't run while another backfill command (remediate, export or import) is running (exit code 2). Other refusals exit with code 1.

## Importing results (needs a terminal)

Loads a zip made by the export into staging or prod, as finished results. After that, sending the same PDF to the API returns the result at once, with no new work. Background: [ADR 0048](adrs/0048-import-backfilled-remediations.md).

```
python manage.py import_backfilled_remediations_from_zip --service-account 3 --bundle /exports/county-a.zip
```

- `--service-account` must be the account the zip was made for: id, name and organization must all match.
- The release must match too. Run the import from the same release that made the zip.
- The zip is checked completely before anything is stored. If anything is wrong, nothing is imported and the message says what.
- A PDF that already has a result (or a job waiting or running) here is left alone, never replaced. Run the same zip twice and the second run skips everything and exits 0.
- It is all or nothing. If it fails part-way, it stores nothing.
- If someone submits one of the files while it runs, it stops and changes nothing. Add `--replan-if-changed` to make it work out again what to load (up to 3 times) instead.
- Dates are kept from the zip, so the account's submission limit is not used up.
- Only one backfill command can run at a time.

| Code | Meaning |
|---|---|
| 0 | Done, including "everything was skipped". |
| 1 | The zip or the account was refused, or the import failed. Read the message. |
| 2 | Another backfill command is running. Wait, then run again. |

## Deleting

Deleting an account also deletes its tokens, so they stop working. This can't be undone.
