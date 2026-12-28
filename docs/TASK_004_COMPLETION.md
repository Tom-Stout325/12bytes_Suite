# Task 004 completion report

## 1. Implementation summary

MoneyPro Job Detail now connects the existing invoice, transaction and mileage modules. It shows billing, cash performance and recent records, opens a printable profitability report, and downloads a portable job ZIP. Current and archived jobs share the same financial calculations. A two-stage deletion flow protects associated records.

Task 003 job information, documents, special requests, airspace tracking, operational waivers and visual-observer fields remain available. The changes build on the working tree supplied for this task. Delivery consists of local source and migrations. Production and the configured development database received no migrations or data writes during implementation.

## 2. Pre-implementation audit

| Area | Finding and resulting change |
| --- | --- |
| Jobs | Existing job numbers, client, year, type and active/inactive status already serve other modules. Archive state needed separate fields. Job Detail had a Linked Activity placeholder and a separate delete card. |
| Ledger | Income, expenses and other posting types share the Transaction model. It already supports optional job assignment, contacts, receipts, subcategories, signed refunds and vehicle classification. The form previously hid the job field for some subcategories. |
| Invoices | Each invoice has one optional job, many items and potentially multiple explicit payments. Mark Paid can link a ledger posting. Historical postings may carry only an invoice number. Invoice lines supply current totals. Separate tax or discount fields are absent from this model. |
| Mileage and tax | Mileage entries already identify the business, vehicle, trip type, optional job and date. The existing annual vehicle tax service supplies confirmed deduction elections, business-use allocation and mileage rates. Schedule C and capital reconciliation already supply reporting rules. |
| Documents and operations | JobDocument holds the original storage reference and filename. Both JobDocument and the independent OpsPlan previously cascaded on job deletion. Direct flight-log-to-job attribution is unavailable. Job-owned special requests also cascade. |
| Security and UI | Active business membership, Task 003 role checks, Bootstrap modals, MoneyPro currency formatting and the existing PDF renderer provided the integration points. Existing test infrastructure covers the affected applications. |

## 3. Files created

- `docs/TASK_004_COMPLETION.md`
- `documents/migrations/0003_alter_jobdocument_job.py`
- `ledger/job_lifecycle.py`
- `ledger/job_navigation.py`
- `ledger/migrations/0013_job_archived_at_job_archived_by.py`
- `ledger/templates/ledger/jobs/_single_submit.html`
- `ledger/test_job_financials.py`
- `operations/migrations/0002_alter_opsplan_job.py`
- `reports/job_exports.py`
- `reports/job_financials.py`
- `reports/templates/reports/jobs/_financial.html`
- `reports/templates/reports/jobs/_header.html`
- `reports/templates/reports/jobs/_metrics.html`
- `reports/templates/reports/jobs/_recent.html`
- `reports/templates/reports/jobs/paper.html`
- `reports/templates/reports/jobs/report.html`
- `vehicles/templates/vehicles/vehicle_miles_detail.html`

## 4. Files modified

- `documents/models.py`
- `invoices/forms.py`
- `invoices/services.py`
- `invoices/templates/invoices/invoice_form.html`
- `invoices/templates/invoices/invoice_list.html`
- `invoices/views.py`
- `ledger/models.py`
- `ledger/static/ledger/js/transaction_requirements.js`
- `ledger/templates/ledger/jobs/job_confirm_delete.html`
- `ledger/templates/ledger/jobs/job_detail.html`
- `ledger/templates/ledger/jobs/job_list.html`
- `ledger/templates/ledger/transactions/transaction_form.html`
- `ledger/templates/ledger/transactions/transaction_list.html`
- `ledger/urls.py`
- `ledger/views.py`
- `operations/models.py`
- `reports/urls.py`
- `vehicles/templates/vehicles/vehicle_miles_form.html`
- `vehicles/templates/vehicles/vehicle_miles_list.html`
- `vehicles/urls.py`
- `vehicles/views.py`

These paths describe differences from the supplied Task 003 working tree, including files that were already under development when this task started.

## 5. Models and relationships

Job now has a nullable, indexed `archived_at` and a nullable `archived_by` user reference with `SET_NULL`. Job queries continue to use the existing manager. The original active/inactive status has its own field.

JobDocument and OpsPlan now protect their parent job from deletion. Invoice, Transaction, VehicleMiles and RecurringExpense already provided this protection. Owned special requests can be removed with an otherwise deletable job. Archive and restore use the existing Django admin history table.

## 6. Database migrations

| Migration | Purpose |
| --- | --- |
| `documents.0003_alter_jobdocument_job` | Protect jobs that own uploaded documents. |
| `ledger.0013_job_archived_at_job_archived_by` | Add the archive timestamp, its index and the responsible user. Existing rows start with null archive fields. |
| `operations.0002_alter_opsplan_job` | Protect jobs referenced by independent operations plans. |

All three are schema or model-state migrations. There is no renumbering, backfill, reset or reseeding operation. A disposable upgrade from the Task 003 schema preserved identifiers, relationships, operational status and original upload bytes.

## 7. Transaction integration

Add Transaction uses the existing form, sets the active business, supplies the job and its client where applicable, and defaults to the local date. The existing posting type, subcategory, receipt and equipment handling continues to apply. The job is bound and server-validated for job-originated creation. Save and Cancel return to that job. The regular Transactions form supports optional job assignment and reassignment.

## 8. Invoice integration

Create Invoice opens the regular draft and line-item forms with the job, client, available bill-to details, job location and a suggested number/name reference in the memo. Saving snapshots the selected client's billing information. Draft creation and line-item changes are atomic. Existing numbering, sending, line-based totals and payment processing remain in use. Issuing a draft by itself creates no cash receipt.

A selected client's identity must agree with the job's assigned client. The regular invoice editor supports reassignment subject to its existing editability rules and rejects a different job when linked mileage identifies an incompatible job. Job-originated Save and Cancel return to Job Detail.

## 9. Mileage integration

Add Mileage opens the existing Mileage Log with the current business and a locked job. The normal Mileage Log retains assignment and reassignment. The new scoped, read-only detail page gives each recent trip a destination. View All includes every trip year until the user sets a narrower filter. Business mileage uses business-type trip totals. Commuting and personal trips can appear in record counts without adding to business miles.

## 10. Linked Activity

Job Detail shows total invoiced, outstanding, actual income, actual expenses, net cash profit and business miles. It displays all three directly linked record counts and opens each existing module with a validated job filter. The five most recent associated records share one reverse-chronological list. Invoice rows describe billing, transaction rows describe postings, and each row opens the underlying record. Empty jobs show zeros and a clear empty state.

Invoice lines are aggregated independently of payments. Payments are prefetched and related records are fetched in batches. The Jobs list loads client data alongside the job and paginates at 25. Filters for archive state, year, client, job type, operational status, text and sorting work together. Current includes inactive jobs with an empty archive timestamp.

## 11. Profitability calculation

The dashboard, HTML report, print view, PDF and ZIP report use `reports.job_financials.job_figures`. Sent and paid invoices contribute the sum of their live line totals. Each issued invoice contributes its balance above zero after attributable receipts. Draft and void invoices remain visible as associated records. Cash received uses recorded receipts. Actual costs use signed expense postings and include the full business cost of meals and other partially deductible items. Asset, liability and journal entries do not by themselves establish cash income or expense.

Net cash profit equals received income less actual expenses. Margin divides that profit by received income and multiplies by 100. Zero income displays an unavailable margin. Expense shares use each existing category's signed actual expenses divided by the job's total actual expenses, when the denominator is nonzero. All monetary arithmetic uses Decimal.

The reference fixture produced **$3,700.00 received, $925.00 spent, $2,775.00 net cash profit and 75.00% margin**. Meals contributed the full $150.00 to actual expenses.

## 12. Tax summary calculation

Taxable income follows the existing category and subcategory tax flags and signed returns conventions. The known non-vehicle deductible portion uses the effective Schedule C line, existing full/half-meal/non-deductible rules, and capital reconciliation for classified capital postings. Supported non-deductible amounts appear separately. Unclassified costs and discrepancies are identified for review.

The service groups business trips by trip year and vehicle. It uses the existing annual vehicle calculation for the confirmed method, configured rate, allowable posting amounts and allocation. A confirmed actual-expense election uses the allowable vehicle portion and produces zero mileage deduction for that vehicle/year. A standard-mileage election uses the qualifying job miles and that year's rate and excludes covered operating-cost deductions. A missing election, rate, necessary mileage value or incompatible capital election makes the affected estimate unavailable. The report shows vehicle/year details and supported portions.

The tax section is informational. Estimated deductions have no effect on cash profit. The application has no separate cash/accrual election or complete job-level tax-return calculation.

## 13. Duplicate income prevention

The calculation groups related receipts by a valid direct invoice link or a nonempty invoice number within the business. An eligible historical receipt with no job assignment can be attributed through an invoice. The service follows the existing receipt precedence: explicit invoice payments, the linked income posting, then eligible numbered ledger postings. Independent signed refunds reduce cash where a payment reversal has not already represented them. Standalone income is added once. An invoice face amount never becomes a receipt by virtue of its billing status.

When the authoritative receipt amount and classified ledger amount disagree, cash follows the recorded payment source. The affected receipt group's taxability is flagged for review. A paid invoice with recorded receipts below its billed amount also receives a review message. No legacy payment data is rewritten.

## 14. Archive and restoration

Archive and Restore show the job name and number, require confirmation and record the responsible user and action in the existing audit log. Archiving preserves operational status and all related records. It returns to the Archived list. Restore clears the active archive fields and returns to Current. Archived Job Detail displays the archive date and retains document access, reports, download and protected deletion. Job edits and job-originated financial creation are blocked server-side while archived. Existing modules can still process authorized corrections and invoice payments.

## 15. Protected permanent deletion

Delete first performs a read-only count. It shows only nonzero dependency types. A protected current job offers final archive confirmation. A protected archived job explains that it is already archived. For an empty job, OK opens a second confirmation with the job identity and a destructive Confirm button. Cancel and Escape return to the intact job.

Final deletion acquires the business-scoped job row lock and repeats the existence checks inside a transaction. A newly attached record triggers a conflict with the archive alternative. Zero-dollar records count. Django relationship protection also applies to ORM and admin bulk deletion. The PostgreSQL test exercised a real lock wait against a concurrent writer and verified that its zero-dollar invoice survived.

## 16. PDF and ZIP exports

Print and Download PDF reuse the same financial sections and the existing WeasyPrint rendering infrastructure. The paper version contains the job header and available operations dates, financial performance, category expenses, tax and mileage details, generation date and page styling. Interactive controls are confined to the screen view.

The ZIP includes the job summary and profitability PDFs. Drone details, special requests, original documents, invoice PDFs, transaction CSV and mileage CSV are added when applicable. A stored invoice PDF is copied intact. An invoice without a stored PDF is rendered without persisting cached totals. CSV text that could be interpreted as a spreadsheet formula is escaped. Empty data folders are omitted.

The archive is built in a temporary file and served through Django's streaming FileResponse. Uploads are copied in 128 KiB chunks. Safe basenames and case-insensitive numeric suffixes handle paths and duplicate names. A missing registered attachment returns HTTP 409 identifying the item. Other generation failures return HTTP 503. Both failure paths discard the temporary file. A successful response releases it on close.

## 17. Security and business isolation

Job detail, linked lists, reports, files and lifecycle actions resolve through the active business. Job-originated writes require an active owner, admin or member, follow the original form validation, and check the current job under lock on submission. Viewers retain their existing read access. Foreign jobs and malformed job identifiers are rejected. Return destinations are reversed server-side from the authorized job.

Final lifecycle operations require POST, CSRF validation and an expiring signed confirmation bound to the user, business, job, action and record state. Repeated or stale confirmations cannot delete a restored or newly edited job. Existence checks and foreign-key protection remain authoritative. The three job-originated entry forms suppress accidental duplicate browser submissions.

## 18. Automated tests added

Seventeen Django tests in `ledger/test_job_financials.py` exercise existing user-facing routes and the shared service. Coverage includes empty/income-only/expense-only jobs, the reference calculation, multiple invoices, partial receipts, unsigned versus signed representations, refunds, historical blank invoice numbers, category splits, vehicle elections across years, missing mileage rates, tenant isolation and roles.

The suite also exercises prepopulation, assignment and reassignment, filtered lists, archive/restore, archived invoice payment, stale proofs, direct POST, CSRF, deletion protection for each major relation and concurrent PostgreSQL insertion. PDF tests extract text and compare displayed cash figures. ZIP tests read entries and original bytes, test duplicate/traversal-like filenames, and simulate missing storage.

## 19. Test execution results

| Revision and backend | Discovered | Passed | Skipped | Failed |
| --- | ---: | ---: | ---: | ---: |
| Supplied Task 003 baseline, PostgreSQL | 316 | 316 | 0 | 0 |
| Supplied Task 003 baseline, SQLite | 316 | 307 | 9 | 0 |
| Delivered Task 004, PostgreSQL | 333 | 333 | 0 | 0 |
| Delivered Task 004, SQLite | 333 | 323 | 10 | 0 |

The baseline snapshot initially lacked Django's collected static manifest. Running the project's collectstatic step in the snapshot resolved the fixture setup errors. The final full suites used the collected assets and the existing local DJI parser. The additional SQLite skip is the locking test that requires PostgreSQL row-lock semantics.

Headless Chrome exercised the dashboard at 390 px and 1280 px, with all nine actions in order and no horizontal overflow. The browser confirmed Cancel focus, Escape, cancellation at final confirmation, archive and restore, the archived controls, report rendering, and suppression of a second submit on all three job-entry forms.

## 20. Validation results

| Command or check | Result |
| --- | --- |
| `manage.py check` | Zero issues. |
| `manage.py makemigrations --check --dry-run` | No changes detected. |
| `manage.py migrate --plan` | The configured local development PostgreSQL database lists exactly the three Task 004 migrations. Inspection used a read-only connection. |
| `manage.py migrate` on disposable databases | Successful on PostgreSQL and SQLite, including the populated SQLite upgrade rehearsal. |
| Compilation and static checks | Python compilation, JavaScript syntax, focused Ruff correctness checks and Git whitespace checks passed. |
| Upgrade rehearsal | Identifiers, operational status, client, transaction, payment, mileage, operations plan, special request and original upload bytes survived the upgrade. The existing job remained Current. |

## 21. Known limitations and differences from the brief

- Jobs store a year and location. The report uses dated operations plans when available. A dedicated job start/end date would require additional data entry and schema.
- FlightLog has no job relationship. There is no flight-log count, deletion dependency or job-attributed flight export. Independently stored operations plans do have a protected relationship.
- The tax report uses the classifications and annual elections supported by Suites. There is no separate accounting-method selector. Business-wide deductions without an attributable job posting, including manually entered annual vehicle interest, cannot be assigned to an individual job.
- Existing Mark Paid can post the full invoice even when explicit historical partial payments exist. Cash and tax classifications can consequently disagree. The report flags this for reconciliation. It does not introduce a payment-entry workflow or resolve ambiguous historical records.
- Live reports use the existing sent/paid statuses. If an original invoice and its revision both remain issued, each contributes its outstanding billing according to its recorded status. Suites uses Void for cancelled billing.
- Counts and list filters show records directly assigned to the job. Financial receipts can also include eligible historical invoice-linked payments with no direct job assignment. Those receipts can therefore affect totals without increasing the transaction count.
- Browser validation used a disposable local fixture. Physical printing, assistive technology, production-storage behavior and large-volume capacity still require environment-specific acceptance.

## 22. Decisions made without explicit guidance

The report uses five recent records and the existing 25-row Jobs pagination. Invoice billing begins at Sent. Each invoice's displayed balance is floored at zero so overpayment on one invoice cannot erase another invoice's receivable. Ambiguous tax amounts remain in the review list. Job-originated forms keep the originating job fixed, with reassignment available from the regular module.

Independent operations plans and existing recurring-expense associations also protect deletion. A failed ZIP retrieval prevents delivery of a partial archive. The added mileage detail route gives read-only users a destination for an activity link. The original source and working changes were preserved by validating in an isolated copy.

## 23. Exact local migration instructions

From a shell configured for the local Suites development environment, inspect the pending operations:

```sh
cd /Volumes/Apps/_CODING/_SUITES
export DJANGO_SETTINGS_MODULE=project.settings.dev
./venv/bin/python manage.py check
./venv/bin/python manage.py makemigrations --check --dry-run
./venv/bin/python manage.py migrate --plan
```

The plan should list the three migrations in section 6 on the local database examined for this delivery. Apply them when ready for local review, confirm that none remain, and start the development server:

```sh
./venv/bin/python manage.py migrate
./venv/bin/python manage.py migrate --check
./venv/bin/python manage.py runserver
```

## 24. Manual acceptance checklist

Use local test jobs and attachments for the following checks.

- [ ] On desktop and phone, open a current drone job. Check both themes, action wrapping, Task 003 drone fields, special requests and documents. Check dialog focus, Escape and screen-reader announcements.
- [ ] From the job, create income, an expense with a receipt, two invoices and mileage in two years. Check defaults, Save and Cancel. Reassign a permitted entry in its normal module, then verify both jobs' counts and filtered lists.
- [ ] Reproduce the example in section 11. Compare recent activity, category totals, signed refunds, a partially paid invoice and the zero-income margin across the dashboard, report, print preview and PDF.
- [ ] Review a known vehicle/year with an actual-expense election and one with standard mileage. Compare the rates and qualified portions with the existing vehicle report. Check that a missing election/rate displays as unavailable.
- [ ] Archive an inactive job containing records. Verify the organization-wide reports and receivable balance before and after, pay an existing invoice, then restore. Check Current, Archived and All Jobs alongside the original status and audit events.
- [ ] Use an empty disposable job to cancel both delete steps and then confirm deletion. Use a different job with a zero-dollar record or document to verify the archive alternative and the already-archived explanation.
- [ ] Download and extract a representative archive. Compare upload bytes, view stored and rendered invoice PDFs, inspect both CSVs and check filename collisions. Review a multi-page report on the intended printer and a large archive with the local storage configuration.
- [ ] Use a viewer and a second business to confirm the expected read/write boundaries and rejection of foreign job URLs.
