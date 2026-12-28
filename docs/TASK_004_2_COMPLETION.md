# Task 004.2 completion report

## 1. Implementation summary

MoneyPro now reconciles historical transportation expenses with the vehicle election, the expense’s classification and its documented business allocation. The profitability report identifies covered fuel separately and directs each open issue to its source. Owners and admins can review historical expenses, preview selected corrections and configure dated mileage rates.

## 2. Pre-implementation audit

A Ledger transaction is the tax posting. The shared annual vehicle service reads it directly and resolves an append-only posting decision first, then a subcategory default that was already effective on the posting date and already existed at creation. Attaching the vehicle resolves attribution. It cannot establish the historical expense class. The supplied Martin warning sequence agrees with that precedence. A confirmed annual election and rate can support the mileage calculation while the fuel remains unreviewed. The job report sent both problems to the annual form, and categorized the difference between a covered posting and its zero separate deduction as non-deductible.

The annual service already calculates covered operating costs, rental and tracked-vehicle attribution, depreciation conflicts, interest and separate allowances. The job service lacks a per-posting covered bucket. Ordinary rentals without overrides use normal travel rules. A reviewed rental can use direct or already-allocated amounts, but there is no recorded percentage for a mixed-use receipt. Personal transport can incorrectly fall through to a missing-tracked-vehicle message. Existing single-record reviews have reasons, timestamps, actors and stale-context detection. The annual review filters by year, vehicle and reason. There is no previewed batch classification or assignment workflow. VehicleYear supplies the existing year lock. The application has no general business tax-period close table.

The receipt JavaScript checks the new upload's FileList. Django's model validation uses the retained or replacement receipt. The existing annual rate is a single scalar used by vehicle, invoice and job report paths. No effective-dated configuration or historical rate-revision register exists.

## 3. Martin warning

The change from “Missing Vehicle association” to “Unclassified vehicle expense” was correct. Assigning a vehicle supplied the identity needed to look up the annual election. The old fuel posting still lacked a classification. Changing the subcategory’s default today cannot establish the treatment of that historical purchase. Explicitly reviewing the posting resolves the warning when the rest of its evidence is complete. The release preserves this sequence.

## 4. Existing tax architecture

The calculation starts with business-scoped Ledger postings and their accounting types. Book visibility governs recorded expense reporting. Tax visibility, deduction rules and Schedule C mapping govern ordinary expenses. For vehicle-related postings the latest posting-specific decision takes precedence, followed by the subcategory decision effective when the posting was made. The shared vehicle service resolves transport and attribution, election, allocation, refund linkage and allowable amount. A material change to a reviewed posting makes its original decision stale. Annual Schedule C excludes postings already handled by the vehicle or capital calculation before adding supported amounts.

## 5. Transportation-specific treatment

Tracked business use follows the confirmed vehicle/year method. Under actual expenses the eligible allocation can use annual odometer evidence, an already allocated amount, direct attribution or a documented percentage. Parking, tolls, eligible interest and property tax retain their existing separate rules. A personal-vehicle posting with insufficient evidence identifies the missing deduction method and takes the reviewer to the transaction. Ordinary lodging, airfare and camper propane retain their existing expense treatment. A shared parent category cannot establish a vehicle expense.

## 6. Standard mileage coverage

The Tax Summary displays signed qualifying operating expenses in **Expenses Covered by Standard Mileage**. The row explains why the actual expense remains in financial profitability. The mileage deduction enters Total Tax Deductions once. Covered amounts enter neither deductible expenses nor non-deductible portions. If a reviewer records an explicit percentage, only the supported portion is covered. A matching, linked same-year credit reverses its original treatment. An unsupported reversal remains open for review.

## 7. Rental cars

An ordinary qualifying rental uses its travel subcategory and needs no fleet vehicle or election. A reviewer can separately identify fuel or a short-term rental charge and record the documented business share. Existing vehicle-lease decisions retain their own classification. A saved percentage from 0 through 100 supports partial business use. The category deduction rules and tax visibility still apply.

## 8. Historical classification behavior

A subcategory default is prospective. Both its effective date and the time it existed are checked against the posting. Saving a decision for a historical posting appends its actor, time, context, classification, allocation and reason. The transaction keeps its amount, date, receipt and financial links. Individual review is the explicit route for replacing a prior decision. The previous decision stays in history.

## 9. Historical review

Open **Reports → Tax Review → Historical transportation review** as an owner or admin. The initial view uses the current tax year and open issues. Filters include dates, expense category and subcategory, transport, vehicle, job, classification status and allocation. Each page displays up to 25 expenses. Select rows and propose a classification and allocation. Preview shows selected and eligible counts and signed amounts, current and proposed treatment, exclusions and the potential separate deduction per posting. Confirming creates only the eligible decisions shown. A correction that leaves an annual issue outstanding continues to show that issue.

## 10. Bulk vehicle assignment

The same review page supports assigning selected historical expenses to an active tracked vehicle. Preview compares the transport and vehicle. Confirmation updates those two fields and the normal update timestamp. Changing attribution can expose an unresolved historical classification, which requires separate review. Reviewed transactions and effective confirmed classifications are protected. Rental reassignment requires a separate explicit acknowledgment that their original transport was incorrect. The source, destination and any equipment-linked vehicle year are checked for locks.

## 11. Default travel vehicle

Owners and admins can set or clear **Default business travel vehicle** on the Vehicles list. The preference is scoped to the business. At most one vehicle can hold it. A new transaction suggests the active preferred vehicle when Business vehicle is selected. The user can choose another eligible vehicle. Opening an existing transaction preserves its own selection. Rental and personal selections get no suggested tracked vehicle. All businesses start with no preference.

## 12. Receipt indicator

Chrome reproduced the old “1 missing” badge alongside a valid saved attachment and an empty new-upload input. The checklist now reads the existing attachment, file input and clear checkbox together. It names any missing fields. Clearing a required receipt produces a Receipt warning. A replacement restores a complete status. A conflicting clear and upload asks the user to choose. Server-side validation still enforces the receipt requirement. The recurring-expense form supplies the same existing-file information to the shared script.

## 13. Effective-date mileage rates

**Manage dated mileage rates** is available from an existing annual vehicle record. Each inclusive period belongs to one vehicle and tax year. Its rate can have up to three decimal places. Periods may have gaps and cannot overlap. When a schedule exists, each qualifying trip uses its dated rate. A gap leaves the affected deduction unavailable and identifies the trip date. With no schedule, the existing configured annual rate remains effective. Clearing the last period requires explicitly opting back into the saved annual rate. Changes require a reason and record the previous and new schedule in the Django admin audit log. Confirmation of the annual deduction method and applicable eligibility checks still apply.

Rates in this report are synthetic or user-supplied acceptance inputs. The release adds no statutory rate data.

## 14. Annual, vehicle and job report consistency

The shared annual service now supplies per-posting coverage, supported expense allowances and dated mileage results. Schedule C and the tax packet use that service. Job profitability uses the posting results plus its own linked, dated mileage. Vehicle summaries identify rate gaps, and the yearly mileage report marks provisional results. The invoice worksheet also uses the vehicle results and dated trips for transportation estimates. The earlier discrepancy was at job level, where covered operating costs appeared as non-deductible. Archived job postings remain available to annual and job calculations. All four profitability outputs share the same figures and Tax Summary template.

## 15. Martin reference fixture

The isolated fixture started with an explicitly unreviewed $60.62 fuel purchase. The mileage deduction was already calculable. Reviewing fuel as a vehicle operating expense under the confirmed standard-mileage election produced the following results across job and annual calculations.

| Metric | Amount |
|---|---:|
| Income | $3,700.00 |
| Actual expenses | $115.72 |
| Net Actual Income | $3,584.28 |
| Actual Profit Margin | 96.87% |
| Deductible Non-Vehicle Expenses / Total Deductible Expenses | $55.10 |
| Expenses Covered by Standard Mileage | $60.62 |
| Deductible Mileage Amount, 537.7 miles at the configured $0.760 | $408.65 |
| Total Tax Deductions | $463.75 |
| Non-Deductible Expenses or Portions | $0.00 |
| Net Taxable Income | $3,236.25 |
| Taxable Income Margin | 87.47% |

The incomplete warning cleared after the historical review. Automated checks also archived the synthetic job and compared its PDF and archived profitability PDF.

## 16. Rental reference fixture

The separate $3,700 job contained $400 of short-term rental charges, $100 of rental fuel and $300 of lodging. Book expenses and tax deductions both totaled $800. Cash profit and net taxable income were each $2,900. Both margins were 78.38%. The fixture required no tracked vehicle, election or mileage deduction.

## 17. Mixed transportation fixture

Adding $50 of tracked fuel and 100 qualifying miles at $0.760 to the rental fixture produced $850 of actual expenses, $50 covered by mileage, $800 of deductible non-vehicle expenses, $76 of mileage and $876 of total deductions. Changing the $100 rental-fuel receipt to documented 37.50% business use reduced total deductions to $813.50 and identified $62.50 as non-deductible. Job and Schedule C results agreed.

## 18. Files created and modified

| File | Change |
|---|---|
| `docs/TASK_004_2_COMPLETION.md` | Created |
| `invoices/templates/invoices/invoice_detail.html` | Modified |
| `invoices/views.py` | Modified |
| `ledger/forms.py` | Modified |
| `ledger/migrations/0014_remove_vehicletaxclassification_vehicle_tax_classification_choices_and_more.py` | Created |
| `ledger/models.py` | Modified |
| `ledger/static/ledger/js/transaction_requirements.js` | Modified |
| `ledger/tax_locks.py` | Created |
| `ledger/templates/ledger/recurring_expenses/recurring_expense_form.html` | Modified |
| `ledger/templates/ledger/transactions/transaction_form.html` | Modified |
| `ledger/templates/ledger/transport_history.html` | Created |
| `ledger/templates/ledger/transport_preview.html` | Created |
| `ledger/templates/ledger/vehicle_tax_decision.html` | Modified |
| `ledger/transport_review.py` | Created |
| `ledger/urls.py` | Modified |
| `ledger/vehicle_tax_choices.py` | Modified |
| `ledger/vehicle_tax_views.py` | Modified |
| `ledger/views.py` | Modified |
| `reports/job_financials.py` | Modified |
| `reports/schedule_c.py` | Modified |
| `reports/templates/reports/jobs/_financial.html` | Modified |
| `reports/templates/reports/jobs/_style.html` | Modified |
| `reports/templates/reports/tax_review.html` | Modified |
| `reports/test_transportation.py` | Created |
| `reports/vehicle_tax_review.py` | Modified |
| `vehicles/migrations/0009_vehicle_is_travel_default_and_more.py` | Created |
| `vehicles/migrations/0010_vehicle_year_rate_periods.py` | Created |
| `vehicles/mileage_rates.py` | Created |
| `vehicles/models.py` | Modified |
| `vehicles/queries.py` | Modified |
| `vehicles/rate_views.py` | Created |
| `vehicles/tax_calculation.py` | Modified |
| `vehicles/tax_status.py` | Modified |
| `vehicles/templates/vehicles/_used_rates.html` | Created |
| `vehicles/templates/vehicles/mileage_rates.html` | Created |
| `vehicles/templates/vehicles/vehicle_detail.html` | Modified |
| `vehicles/templates/vehicles/vehicle_list.html` | Modified |
| `vehicles/templates/vehicles/vehicle_year_form.html` | Modified |
| `vehicles/templates/vehicles/yearly_mileage_report.html` | Modified |
| `vehicles/urls.py` | Modified |
| `vehicles/views.py` | Modified |

## 19. Database migrations

Ledger 0014 adds the optional percentage and extends the validated classification and allocation choices. Vehicles 0009 adds the default-vehicle flag and enforces uniqueness per business. Vehicles 0010 adds the optional rate schedule. Each is a schema migration. They contain no transaction updates, election confirmations, rate replacements or historical review operations. Fresh disposable PostgreSQL and SQLite databases applied all migrations. A read-only check of the configured local development PostgreSQL database found exactly these three pending migrations. Earlier Task 004 and Task 004.1 migrations were applied there.

## 20. Security and audit safeguards

Historical review, default-vehicle configuration and rate administration require authenticated management access in the active business. Writes require POST and Django CSRF validation. A bulk preview signs the user, business, selection, proposal and recalculated state for 15 minutes. Confirmation revalidates the selection, ownership, applicable locked periods, eligibility and current financial effects inside a transaction. Conflicting or replayed submissions require a fresh preview. PostgreSQL serializes competing confirmations using the existing business lock and locks selected transactions. Assignment and classification confirmations record the actor, time, reason and before/after details. Report-return links are generated from a validated local job in the active business.

## 21. Automated validation

| Full Django suite | Passed | Skipped | Failures / errors |
|---|---:|---:|---:|
| PostgreSQL 17 | 355 | 0 | 0 |
| SQLite | 344 | 11 | 0 |

Both runs discovered 355 tests. PostgreSQL completed in 79.474 seconds and SQLite in 76.035 seconds. PostgreSQL executed the two-connection confirmation test. Two simultaneous submissions of the same preview yielded one committed decision, one audit entry and one conflict response.

Regression coverage includes Tasks 004 and 004.1, signed refunds, percentage allocations, prospective defaults, the three reference jobs, parking, tolls and separately allowable expenses, archived jobs, permissions, tenant boundaries, CSRF, stale and duplicate submissions, concurrent PostgreSQL confirmations, audit entries, locked years, attachment handling, rate boundaries and missing periods. The tests extract text from the downloaded and archived PDFs.

Django system checks and migration drift checks passed. The configured development migration plan was inspected with PostgreSQL enforcing read-only access. Python compilation, targeted Ruff correctness checks, JavaScript syntax checks and patch whitespace checks passed.

## 22. Browser validation

Headless desktop Chrome used a newly migrated local fixture with synthetic receipts and an authenticated owner. At 1280 px and 390 px the report and historical review list fit the viewport. Chrome followed the transaction-specific warning, saved the individual decision and returned to the reconciled Martin report. It checked an existing saved receipt, clearing, replacement, the rental form without a vehicle, selected batch preview, rental exclusion, confirmed vehicle assignment and a documented 75% rental classification. A new transaction suggested the configured vehicle and cleared it when switched to rental. The print command invoked the control-free print layout, Chrome rendered it as a PDF, and the download endpoint returned a PDF. A separate browser run saved two dated rates and returned to a report valuing 537.7 miles at the applicable fixture rate of $0.600, or $322.62. Cash profit stayed at $3,584.28.

## 23. Known limitations

The existing application has vehicle/year locks and no business-wide tax-period close record. Ordinary rentals have no vehicle year to lock. Historical status filtering evaluates scoped postings and vehicle calculations for the selected dates before pagination. Narrowing the date range limits work on large ledgers. A posting preview reports the separate transaction deduction or an unresolved condition. It cannot predict a final return-wide liability. Mileage subtotals are rounded to cents by vehicle, year and applicable rate period. Rounding separate jobs can give a one-cent difference from rounding their aggregate. Browser validation used Chrome with emulated viewport widths. No physical mobile device was tested.

## 24. Implementation decisions and deviations

Both optional enhancements were implemented. Rate periods are stored on the existing annual record and changes use the existing audit log. Documented percentage allocation and a distinct short-term rental classification were added to the existing decision model. Bulk selection is capped at 200 transactions per preview. Previously reviewed postings, effective nonblank defaults and refunds requiring original-posting evidence are directed to individual review. Historical transport changes and tax classification remain separately confirmed actions. No requested feature was deferred. The implementation and validation used synthetic jobs and left the actual Martin job untouched.

## 25. Exact local migration commands

Run these from the Suites checkout after reviewing the pending plan.

```sh
cd /Volumes/Apps/_CODING/_SUITES
export DJANGO_SETTINGS_MODULE=project.settings.dev
./venv/bin/python manage.py check
./venv/bin/python manage.py makemigrations --check --dry-run
./venv/bin/python manage.py migrate --plan
```

When ready to apply the reviewed plan locally, run:

```sh
./venv/bin/python manage.py migrate
./venv/bin/python manage.py migrate --check
./venv/bin/python manage.py showmigrations ledger vehicles
```

## 26. Manual acceptance checklist

- Open a tracked fuel purchase with a saved receipt. Verify its attachment satisfies the checklist, and clearing a required receipt identifies the missing field.
- Open a historical unresolved job. Check that its warning names the expense, amount, date, transport, vehicle if applicable, and correct repair action.
- Review the synthetic or chosen expense using supporting evidence. Confirm that saving returns to the originating report and leaves cash profit unchanged.
- Compare the on-screen report, print view, downloaded PDF and profitability PDF inside the Job Archive ZIP. Check the covered amount, independent mileage deduction and both margins.
- Review a short-term rental and a mixed job. Verify ordinary rental travel uses its supported business share and receives no fleet mileage.
- Preview a selected historical assignment. Inspect exclusions, totals and the proposed vehicle. Cancel and confirm the underlying transaction is unchanged.
- On an unlocked test vehicle/year, enter two dated rates and log trips on both sides of the boundary. Check the per-period summary and the explicit incomplete result for a gap.

## 27. Safely reviewing existing historical fuel

1. In Tax Review open Historical transportation review. Set the correct year or dates and fuel subcategory. Use transport, vehicle and job filters to narrow the selection.
2. Open a transaction and check its receipt, original description, date, job, invoice and actual means of travel. A shared fuel subcategory is insufficient evidence of vehicle use.
3. If transport is wrong, select only verified records, choose **Assign tracked vehicle**, select the vehicle and enter the reason. On **Preview Changes**, compare old and proposed transport, amounts and exclusions. Cancel if evidence is missing. Confirm only the intended eligible rows.
4. For a historical fuel classification, use **Review Tax Classification** on the job warning or select eligible rows in historical review. Choose the classification and documented allocation. Compare the before/after deduction and remaining issues in preview, then explicitly confirm.
5. For a reviewed posting or refund, use individual review and retain the reason and original-posting evidence. For an annual warning, open the linked annual record or rate schedule. Checking a vehicle or changing a future default does not resolve a missing historical decision.
6. Return to profitability and reconcile cash expenses, covered expenses, deductible expenses and mileage. Review the same year in Schedule C. Preserve earlier exports for comparison when intentionally reviewing a historical period.

Implementation stopped after local validation and report delivery. Deployment and review of existing business records remain under the operator’s control.
