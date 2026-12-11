# Suites production release and recovery

## Scope and roles

This procedure is for Heroku app `suites`. The prepared upgrade assumes production starts at release `v51`, commit `ba5426f1`. The candidate includes nine schema migrations and the transaction subcategory hotfix. Confirm the actual live state before using those assumptions. Use a maintenance window with all database writers fenced. The upgraded database cannot safely serve v51 writes.

The release operator manages the build, dynos, and release. The database operator verifies the checkpoint, controls the write fence, and owns recovery. The application and accounting owners approve smoke tests and financial comparisons. Record the release SHA, migration plan, checkpoint identifier, approval decisions, and timestamps in a private operations record. Keep config values, database connection details, logs with customer data, and financial comparisons outside this runbook.

**All Heroku checks and operations in this runbook require an authorized production session and verification against the actual app.** Local release preparation did not run them.

## 1. Verify the release and configuration

1. Confirm the Heroku account, team, region, app, database attachment, current release number, and code SHA. Compare the production migration history to the release plan. Stop if the live code, attachment, or migration state differs from expectations until the plan and recovery point are updated.
2. Prepare a clean, approved release commit. Confirm the transaction hotfix is included, the nine migrations are unchanged, and the artifact contains no financial audits, exports, local databases, credentials, media, or backup files. Verify the build input as well as the resulting slug because slug exclusions do not sanitize the Git repository or its history.
3. Verify the approved buildpacks and order on Heroku. Confirm Python 3.12, PostgreSQL support, Rust compiler and DJI parser build, WeasyPrint native libraries, and successful static collection. The [Procfile](../../Procfile) starts Gunicorn and runs `python manage.py migrate --noinput` during release. WhiteNoise uses the collected manifest. The Rust buildpack must generate the parser during the build and the resulting executable must be available at the configured path. The release should not depend on a workstation copy in `target/`.
4. In the approved secret-management interface, verify `DJANGO_SETTINGS_MODULE=project.settings.prod`, a nonempty deployment-managed `SECRET_KEY`, the intended Postgres attachment and SSL mode, `ALLOWED_HOSTS`, and `CSRF_TRUSTED_ORIGINS`. Verify configuration without dumping config vars or database URLs into logs or tickets. Keep the signing key stable unless a separate rotation is approved. Verify SMTP and media storage configuration if enabled, using the actual provider and bucket. Check `DJI_PARSER_PATH` and the presence of `DJI_API_KEY` if encrypted DJI parsing is enabled. Verify any Redis, Celery and scheduler configuration that this app actually uses.
5. Confirm the actual process inventory and record current dyno counts, worker and scheduler state, pending jobs, integrations, and any other app attached to the database. Record the old artifact reference and confirm the platform procedure for attaching a recovered database and running v51 without immediately migrating it forward. Rehearse that app/database switch in a nonproduction environment that uses the same attachment and deployment setup.

## 2. Fence writes and establish the checkpoint

1. Announce the approved maintenance window and place the public application into maintenance. Prevent existing and incoming web dynos from writing, including admin, API, webhook, and one-off traffic. Scale or otherwise stop write-capable web and worker processes using the verified formation. Maintenance mode by itself does not stop one-off dynos, workers, or direct clients.
2. Pause scheduled tasks, recurring posting, queued job consumers, invoice actions, imports, and any external integration or shared database consumer with write access. Drain in-flight work or account for its retry behavior. Verify restoration jobs and backup helpers are not writing application records.
3. Have the database operator confirm that no legacy session can write. Use a verified database-level or connection-level control where available, without denying the approved backup and migration roles the access they require. Confirm active transactions have drained and reconnecting legacy clients are still fenced. Record the fence and keep it in effect through migration and smoke tests.
4. Take a fresh pre-release database checkpoint **after** the fence is verified. Confirm it covers the intended attachment, completed successfully, is retrievable by the recovery operator, and records the correct timestamp and old migration state. Restore a verification copy to a separate database and verify integrity, v51 compatibility, and the expected business and aggregate counts. Verify recovery permissions, capacity, and acceptable restoration time during the window. Protect the original checkpoint and record any needed media versions or separate backup identifiers.
5. Capture the restricted pre-release baseline by business and fiscal year. Include transaction counts by type, stored and refund-adjusted amounts, purchase amounts and equipment links, job and vehicle attribution, invoice income links and payments, and recurring run counts. Save the old P&L, Schedule C and tax packet results separately. Before release, accounting must approve the expected reporting differences and specify which provisional outputs may be shown.

## 3. Deploy and monitor migrations

1. Submit the approved artifact only after the release and database operators confirm the fence and checkpoint. Watch the Heroku build and release output for dependency resolution, Rust compilation, static-manifest generation, and the release migration process. Confirm the release phase uses production settings and the intended database attachment.
2. Monitor the migration plan, database locks and duration. Verify each expected migration completes and the candidate reports an empty pending plan. Django can commit migrations individually. An unsuccessful release can leave earlier migrations applied while Heroku still identifies v51 as the active app release. Keep v51 writers fenced in that case.
3. Start the candidate in a controlled smoke-test configuration while public writes, schedulers, workers and external integrations remain fenced. Confirm the running SHA and schema. Use test tenants and approved test records for write probes. Keep real email, customer charges, and unapproved outbound operations out of smoke tests.

## 4. Smoke tests and reopening

| Area | Acceptance check |
| --- | --- |
| Access and build | HTTPS login, static assets and mobile navigation work. A user cannot read or write another business's records. Verify the parser executable and load an existing flight log. Test encrypted DJI parsing only with an approved sample and configured service. |
| Ledger | Create an ordinary expense and income posting in the test tenant. Edit an expense into Vehicle Expenses with the applicable required fields. Cross-type changes and invalid selections show form errors. Confirm refund treatment and no HTTP 500. |
| Equipment and recurrence | Test an equipment purchase, existing link, duplicate submission, and one recurring run with a repeat attempt. Confirm purpose and tenant scoping. |
| Jobs and invoices | Open existing jobs and invoice details. Verify approved draft, payment, and PDF workflows with test records and check the explicit income link. |
| Reporting and exports | Open P&L, Schedule C, vehicle reports and tax packet PDF. Check provisional notices and owner-approved deltas. Confirm a business-scoped CSV and backup export use the expected permissions and fields. |
| Financial baseline | Re-run the snapshots on the same production rows, excluding controlled smoke records from the comparison. Counts, recorded values, refund semantics and historical associations should reconcile. Investigate every unexplained delta. Review calculated reporting differences separately from ledger data changes. |

Reopen only when the candidate and schema match, all planned migrations are recorded, smoke tests pass, the reconciled baseline is accepted, operators have access to the recovery checkpoint, and accounting and operations approve. Resume writers in a known order. Restore the intended web, worker, scheduler and integration configuration, watching for queue replays, duplicate postings, error rates, and unexpected financial changes. Record when ordinary production writes reopen. That timestamp determines which recovery procedure applies.

## 5. Recovery before production writes reopen

1. Keep the fence active. Capture the failed release, migration status, current database state, and relevant sanitized logs. Retain the failed database and checkpoint. Stop the candidate and any automated job that could continue making writes.
2. Restore the pre-release checkpoint to a separate database. Verify the recovery point, old migration history, financial baselines and v51 smoke checks. Confirm the authorized Heroku attachment switch and the selected v51 artifact are compatible. When starting v51 on the recovered database, ensure its release procedure cannot migrate that database to the candidate schema.
3. Switch v51 to the recovered database using the rehearsed process. Verify the attachment and revision from the running application before lifting the fence. Restore the matching media access and worker configuration. Retain the failed upgraded database for diagnosis and record the recovery outcome.
4. Use schema reversal only under a separately approved plan with the candidate migration files, a current backup of the failed state and evidence that no required candidate data will be discarded. Reversal removes candidate review records, equipment purpose and identification, vehicle confirmations, links and submission markers. A Heroku code rollback alone is unsafe against the upgraded schema.

## 6. Forward repair after production writes resume

Fence writes again if the failure threatens financial integrity. Preserve the upgraded database, media, queue state, and the pre-release checkpoint. Record the affected period and verify whether new transactions, invoice payments, recurrence runs, tax reviews, equipment links, upload records or idempotency markers were created.

Prefer an approved forward application or migration fix that preserves the new writes. Test it on a disposable copy and repeat the release and financial verification. If restoration becomes unavoidable, reconcile and explicitly replay or otherwise preserve every accepted post-checkpoint change. Include payment state, uploads, recurring execution records and external side effects. Reopen only after the release operator, database operator and accounting owner approve the reconciled state.
