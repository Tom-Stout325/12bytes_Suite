# Task 004.1 completion report

## 1. Implementation summary

Job-originated invoices now start with the numeric job reference. Mileage entry offers the job’s invoices, explains rejected fields, preserves input and protects against a repeated submission. Profitability reports share one set of cash and tax calculations across screen, print, PDF and job ZIP. Expense display preferences are stored per business. Vehicle review identifies missing tax configuration and links authorized users to the existing annual form.

The Dallas acceptance fixture reconciled to **$3,700.00 invoiced and received, $0.00 outstanding, $834.13 spent, $2,865.87 cash profit, 77.46% actual margin and 2,469.4 business miles**. All financial examples in validation used disposable records.

## 2. Mileage saving defect

The original access log records a POST with HTTP 200. It contains neither the submitted values nor the form errors. On the pre-correction code, a job-originated form offered an invoice assigned to a different job. Submitting that choice with otherwise valid vehicle, date, mileage type and odometers returned HTTP 200, created no trip and produced the model validation error “Selected invoice does not belong to the selected job.” Submitting the same values with the matching invoice returned HTTP 302 to Job Detail and saved the trip. The template collected every field’s errors beside the date, which obscured the reason for rejection.

The form now scopes invoice choices before validation, sets the business on the model instance, shows a labeled error summary and places messages alongside the affected fields. The browser confirmed that an invalid end odometer retained the note and readings, and that correcting the reading saved the trip and displayed the success notification. These reproduce specific causes of the reported behavior. The original submission’s exact failing field remains unknown.

## 3. Invoice numbering

The form extracts a complete six-digit ASCII number from the job reference and checks its year against the job year. It preserves leading zeroes. A standard job such as `NHRA-260022` proposes `260022`. A malformed number, revision suffix or inconsistent job year leaves the field blank with an instruction to enter an unused YYNNNN number. A job-originated invoice requires an explicit number at Save.

The form validates against the submitted issue date, including when the user changes its year. An existing business invoice number produces a field error, including a collision during a concurrent save. A second invoice for the same job can use a different number entered by the user. Independent creation continues to use the existing preview, counter and allocator. No existing invoice was renumbered.

## 4. Mileage invoice association and save behavior

The job-originated form selects the sole associated invoice, offers only that job’s invoices when several exist, and allows the selection to be cleared. A job with no invoices opens with a blank selection. The job and business are server-resolved. The model validates agreement between invoice and job whenever both are supplied, including an invoice that has no assigned job. The regular Mileage Log retains its business-wide selector and normal return path.

Success redirects to the originating job, where Linked Activity reads the saved trip immediately. Browser button disabling prevents accidental double-clicks. Each newly opened job-originated form also carries a signed submission identifier. A repeat POST with the same identifier returns to the job and preserves a single trip, including when two tabs submit the same rendered form. Independently opened forms can record legitimately identical travel.

## 5. Report layout

The desktop header places business, job, client, year, location and available operations dates on the left. Status, archive information, generation date and report actions occupy the right. On narrow screens the sections stack and the actions wrap. Financial performance displays all nine requested metrics. Business miles use grouping separators.

The paper template has a two-column header, grouped metrics and page-break styling. Interactive navigation, configuration and customization controls are restricted to the on-screen report.

## 6. Financial calculations

The shared job service still reconciles live invoice lines, issued balances, receipt representations and signed postings. Actual expenses include the full signed cost of each expense and its refunds. Net cash profit and Net Actual Income both read the same income-minus-expenses property. Actual Profit Margin divides that result by actual income and is unavailable when actual income is zero.

The Dallas fixture reproduced travel expenses of $682.15 and meals of $151.98. Its unconfigured state showed $173.88 in confirmed non-vehicle deductions, a $75.99 non-deductible portion, and an unavailable mileage deduction. Changing the vehicle election preserved every cash metric.

## 7. Taxable Income Margin

Total Tax Deductions adds eligible standard mileage to the deductible expense subtotal. Net Taxable Income subtracts that total from classified taxable income. Taxable Income Margin divides Net Taxable Income by classified taxable income and multiplies by 100. The result can be negative. Zero classified income or incomplete inputs produce an unavailable margin.

With a **test-only** rate of $0.70 per mile and a confirmed standard-mileage election, the Dallas fixture produced a $1,728.58 mileage deduction, $1,902.46 total deductions, $1,797.54 net taxable income and a 48.58% taxable income margin. This is a job-level information measure. The report does not estimate tax liability.

## 8. Tax Summary

Income is labeled as classified taxable receipts. The report shows deductible non-vehicle costs, applicable actual vehicle expenses and the deductible expense subtotal. Existing separately allowable vehicle-related costs, such as eligible parking under standard mileage, receive their own row when present. The total includes them once.

The next rows show the applicable mileage deduction, total deductions, non-deductible expenses or portions, Net Actual Income and Net Taxable Income. Subtotals and final totals have distinct separators. Confirmed portions of incomplete deductions are labeled. Unavailable deductions propagate to dependent totals. Mileage-only uncertainty leaves a separately confirmed expense subtotal visible. The separate Mileage Summary gives vehicle, year, qualifying miles, confirmed method, relevant rate and deductible amount.

## 9. Business expense display preferences

Customize opens a business-scoped list of active expense subcategories. Apply persists the selection for all jobs in the business. Cancel returns to the report. Reset to Default restores grouping by existing expense categories. The absence of a preference row means default grouping. A saved preference with zero selections groups actual costs into All Other Expenses.

Only selected subcategories with activity receive their own rows. Remaining signed costs and refunds go into All Other Expenses. Inactive or deleted selections safely drop from individual display. Names shared by selected subcategories are distinguished by category. The Total Actual Expenses row always appears. Shares use signed actual expenses as their denominator and show a dash when that denominator is zero. Screen, print, standalone PDF and ZIP use the same breakdown.

## 10. Vehicle tax configuration

Job warnings identify the affected vehicle, year and correction. Supported reasons include a missing annual record, an unselected method, an unconfirmed election, a missing mileage rate, incomplete allocation, inconsistent odometers, missing trip distance and conflicting eligibility evidence. Existing annual vehicle calculations determine eligibility and amounts. Eligible standard mileage requires a confirmed method and a configured rate.

Owners and admins can follow Edit Annual Tax Record from the report. It opens the existing edit form, or the existing create form with the vehicle and year prefilled when the row is missing. Save, Back and Cancel return to the validated originating report. The Vehicles list’s former Year button is now Annual Tax Record. The vehicle list, detail, dashboard and annual list share explanatory deduction statuses, including a supported portion when an annual total remains under review.

## 11. Files created and modified

Created files:

- `reports/job_expenses.py`
- `reports/migrations/0001_initial.py`
- `reports/templates/reports/jobs/_known_amount.html`
- `reports/templates/reports/jobs/_style.html`
- `reports/templates/reports/jobs/customize.html`
- `reports/test_job_refinements.py`
- `vehicles/migrations/0008_mileage_submission_token.py`
- `vehicles/tax_status.py`
- `vehicles/templates/vehicles/_allowable_deduction.html`
- `docs/TASK_004_1_COMPLETION.md`

Modified files:

- `invoices/forms.py`
- `invoices/views.py`
- `ledger/test_job_financials.py`
- `reports/job_exports.py`
- `reports/job_financials.py`
- `reports/models.py`
- `reports/templates/reports/jobs/_financial.html`
- `reports/templates/reports/jobs/_header.html`
- `reports/templates/reports/jobs/_metrics.html`
- `reports/templates/reports/jobs/paper.html`
- `reports/templates/reports/jobs/report.html`
- `reports/urls.py`
- `vehicles/forms.py`
- `vehicles/models.py`
- `vehicles/queries.py`
- `vehicles/tax_calculation.py`
- `vehicles/templates/vehicles/home.html`
- `vehicles/templates/vehicles/vehicle_detail.html`
- `vehicles/templates/vehicles/vehicle_list.html`
- `vehicles/templates/vehicles/vehicle_miles_form.html`
- `vehicles/templates/vehicles/vehicle_year_form.html`
- `vehicles/templates/vehicles/vehicle_year_list.html`
- `vehicles/views.py`

The file list uses the supplied Task 004 working tree as its baseline.

## 12. Database changes and migrations

| Migration | Purpose and treatment of existing data |
| --- | --- |
| `reports.0001_initial` | Creates the per-business report preference and its selection table. It creates no default rows. Relationships use the original Business and SubCategory migrations. |
| `vehicles.0008_mileage_submission_token` | Adds a nullable UUID to mileage records and a unique index on non-null business/submission pairs. Earlier trips keep null identifiers. |

Both migrations were applied to disposable SQLite and PostgreSQL databases. The historical PostgreSQL upgrade regression also passed. A read-only check of the configured local development database showed exactly these two migrations pending. No migration was applied to that database, no existing vehicle election was changed, and no deployment was performed.

## 13. Security and business isolation

The active business scopes job, vehicle, invoice, report preferences and tax configuration. Server validation rejects a mismatched selection, foreign related object or foreign return job. Report returns use a local URL generated from an authorized job identifier. Owner/admin tax-election permissions, existing mileage write permissions, authentication and CSRF remain in force.

Users with existing job write access may change the presentation shared by their business. Viewers can read the resulting report. Preference validation checks business ownership both in the form and when adding through the related manager. Receipt deduplication and signed job lifecycle confirmations continue to use the Task 004 implementation.

## 14. Automated validation

| Backend | Discovered | Passed | Skipped | Failed |
| --- | ---: | ---: | ---: | ---: |
| PostgreSQL 17 | 344 | 344 | 0 | 0 |
| SQLite | 344 | 334 | 10 | 0 |

Eleven new tests cover number extraction and collisions, valid and invalid mileage, repeat submissions, the Dallas fixture, cash and tax margins, incomplete elections and allocations, mixed methods, separately allowable costs, preference persistence, isolation, signed refunds and rendered output. The earlier Task 004 invoice test now submits two explicit numbers to match the new entry contract. The full suites include Task 004 archive, restore, deletion protection, payment reconciliation and exports. SQLite skips backend-specific tests, including row-lock concurrency exercised on PostgreSQL.

Django system checks returned zero issues. Migration drift checks reported no changes. Python syntax and focused Ruff correctness checks passed. The configured local PostgreSQL migration plan was inspected with transaction read-only mode enabled.

## 15. Browser validation

Headless Chrome exercised the regular application routes with a disposable owner account. It verified the editable invoice proposal and single-invoice mileage default, submitted invalid odometers, corrected them without re-entering the note, saved mileage and reached Job Detail with a success message. The browser trip added 12.5 miles to the fixture, yielding 2,481.9 miles for this separate export check.

At 1280 px the report used two header columns. At 390 px it stacked the header and wrapped its actions. Neither viewport had document-level horizontal overflow. The browser applied Fuel as a shared selection, verified All Other Expenses, used the missing-record link, cancelled back, saved an unconfirmed annual record, returned to confirm it, and reset preferences to the default.

The Print action invoked the browser print function. Text extraction from the browser’s two-page print output and the two-page downloaded PDF confirmed $2,865.87 cash profit, $834.13 expenses, 77.46% actual margin, 2,481.9 miles and the customized breakdown. Interactive controls were absent. A separate automated test extracted the profitability PDF from an actual job ZIP and compared its cash, tax and expense figures.

## 16. Known limitations and differences from the brief

- The historical mileage POST payload is unavailable. The reproduced invoice mismatch and improved error handling are documented in section 2.
- The ledger schema requires a subcategory on every persisted transaction. The unassigned-subcategory grouping was tested at the presentation boundary with a synthetic row. The transaction schema was preserved.
- Existing invoice-date validation still requires the invoice year prefix to match the issue year. A proposed number from a different job year therefore requires the user to select the appropriate issue date or enter another valid number.
- The additional vehicle-related costs row appears only when needed to explain eligible amounts outside the actual-vehicle method. It keeps the displayed expense subtotal reconcilable under mixed elections.
- Forms already open before the upgrade can submit without the new mileage identifier. Server-side replay protection applies to forms opened after the upgrade. The existing browser duplicate-submit guard remains in place.
- Browser coverage used Chrome and disposable local storage. Physical printing, assistive technology and site-specific storage integrations remain manual acceptance items.

## 17. Decisions made without explicit guidance

Existing owner, admin and member roles can customize the shared expense display. Annual election changes preserve the more restrictive owner/admin authorization. Job references with inconsistent years require manual correction. Distinct expense subcategories with the same name include their category in the customized report. The mileage retry identifier distinguishes repeated submission from two genuinely separate trips with identical readings.

## 18. Exact local migration commands

Run these commands from the Suites development checkout when ready to review the pending migrations:

```sh
cd /Volumes/Apps/_CODING/_SUITES
export DJANGO_SETTINGS_MODULE=project.settings.dev
./venv/bin/python manage.py check
./venv/bin/python manage.py makemigrations --check --dry-run
./venv/bin/python manage.py migrate --plan
```

After verifying that the plan contains the two migrations in section 12, apply them to the local development database:

```sh
./venv/bin/python manage.py migrate
./venv/bin/python manage.py migrate --check
./venv/bin/python manage.py runserver
```

## 19. Manual acceptance checklist

Use a disposable local job when testing writes.

- [ ] Open Create Invoice for a standard job. Check its proposed numeric number, duplicate error, manual override and independent invoice creation.
- [ ] Check mileage defaults for jobs with zero, one and several invoices. Submit an invalid end reading, correct it, save the trip and verify Linked Activity immediately.
- [ ] Review cash profit, both margins, expense and mileage subtotals on a job with an unresolved election. Open the annual form, cancel once, then save a configured fixture election. Compare cash figures before and after.
- [ ] Apply a few expense subcategories, check a second job in the same business, apply an empty selection, then reset. Compare the screen, print preview, downloaded PDF and ZIP profitability PDF.
- [ ] Review the report on the intended phone, in both themes, with keyboard and assistive technology. Check printed page breaks on the intended printer.
- [ ] Check an archived job, viewer permissions, another business, and a vehicle/year with separate actual and standard-mileage treatments. Confirm downloads and historical records remain accessible through the usual routes.
