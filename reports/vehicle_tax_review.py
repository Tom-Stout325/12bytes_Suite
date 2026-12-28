from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.utils import timezone

from assets.permissions import MANAGEMENT_ROLES, equipment_role
from reports.schedule_c import build_schedule_c_report
from vehicles.models import Vehicle

REASON_LABELS = {
    "missing_transport": "Transportation type missing",
    "personal_vehicle_method_unknown": "Personal vehicle deduction method not established",
    "missing_vehicle_year": "Missing annual vehicle record",
    "unconfirmed_election": "Annual deduction method unconfirmed",
    "missing_or_unconfirmed_election": "Annual deduction method missing or unconfirmed",
    "invalid_annual_mileage": "Annual mileage inconsistent",
    "provisional_business_use": "Business use relies on a provisional odometer reading",
    "missing_period_rate": "A trip date has no applicable mileage rate",
    "missing_trip_distance": "Trip distance missing",
    "missing_mileage_rate": "Missing standard mileage rate",
    "no_mileage_entries": "No mileage entries for covered expenses",
    "missing_vehicle": "Missing Vehicle association",
    "asset_only_vehicle": "Asset-only association needs review",
    "conflicting_vehicle_asset": "Vehicle and Asset associations conflict",
    "conflicting_rental_attribution": "Rental and Vehicle associations conflict",
    "inconsistent_business": "Inconsistent business association",
    "unclassified_vehicle_expense": "Unclassified vehicle expense",
    "unresolved_business_allocation": "Business-use allocation unresolved",
    "unresolved_reimbursement": "Reimbursement needs review",
    "refund_original_unresolved": "Refund original posting unresolved",
    "cross_year_refund": "Cross-year refund needs review",
    "refund_classification_mismatch": "Refund classification differs from the original",
    "interest_reconciliation_incomplete": "Interest reconciliation incomplete",
    "interest_sources_conflict": "Ledger and annual interest sources conflict",
    "manual_interest_requires_review": "Declared interest needs reconciliation",
    "scheduled_interest_unverified": "Scheduled interest not verified as eligible",
    "incompatible_smr_depreciation": "Depreciation evidence conflicts with standard mileage",
    "incompatible_smr_asset_section_179": "Asset Section 179 evidence conflicts with standard mileage",
    "depreciation_review": "Depreciation needs review",
    "stale_posting_review": "Posting changed since its tax review",
    "possible_mixed_loan_payment": "Loan payment may include principal and interest",
    "liability_classification_unresolved": "Liability classification unresolved",
    "unexpected_posting_type": "Posting type conflicts with tax classification",
    "conflicting_deduction_rule": "SubCategory deduction rule conflicts with vehicle classification",
    "unsupported_rental_classification": "Rental expense classification needs review",
    "ambiguous_book_journal": "Journal reporting treatment needs review",
    "conflicting_book_posting_type": "Posting type conflicts with book category",
    "section179_service_date_missing": "Section 179 placed-in-service date missing",
    "section179_service_date_invalid": "Section 179 placed-in-service date conflicts with purchase",
    "section179_vehicle_conflict": "Section 179 Vehicle and Asset evidence conflicts",
    "section179_vehicle_election_missing": "Section 179 vehicle election missing or unconfirmed",
    "section179_smr_incompatible": "Section 179 conflicts with confirmed standard mileage",
    "section179_cross_year_source": "Linked Section 179 Ledger evidence is dated in a different tax year",
    "section179_multiple_sources": "Multiple potential Section 179 Ledger sources",
    "section179_eligibility_unverified": "Section 179 eligibility or allowable amount not verified",
    "section179_stale_review": "Section 179 Asset changed after review",
    "section179_amount_conflict": "Section 179 recorded and Ledger amounts conflict",
    "section179_source_conflict": "Section 179 Ledger source needs reconciliation",
    "capital_disposal_review": "Gross equipment disposal proceeds need tax review",
    "book_journal_tax_unverified": "Book journal has no verified tax treatment",
    "capital_posting_unverified": "Depreciation posting has no verified tax treatment",
}


@dataclass(frozen=True)
class ReviewCounts:
    transaction_count: int
    signed_amount: Decimal
    issue_count: int
    reasons: tuple[tuple[str, int], ...]


def summarize_review(items):
    count = Counter()
    postings = {}
    for item in items:
        count[item.code] += 1
        if item.posting_id is not None and item.posting_id not in postings:
            postings[item.posting_id] = item.amount
    return ReviewCounts(
        len(postings), sum((amount for amount in postings.values() if amount is not None), Decimal("0.00")),
        sum(count.values()), tuple(sorted((REASON_LABELS.get(code, code), n) for code, n in count.items())),
    )


def report_review_rows(reports):
    return [
        {"year": report.year, "summary": summary}
        for report in reports
        if (summary := summarize_review([
            *(item for result in report.vehicles for item in result.review),
            *(report.capital.review if report.capital else ()),
            *(item for _, item in report.book_issues),
        ])).issue_count
    ]


class TaxReviewFilter(forms.Form):
    year = forms.IntegerField(min_value=1900, max_value=9998, required=False)
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), required=False)
    reason = forms.ChoiceField(required=False, choices=[("", "All reasons"), *sorted(
        REASON_LABELS.items(), key=lambda choice: choice[1],
    )])

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vehicle"].queryset = Vehicle.objects.filter(business=business).order_by("label", "pk")
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-select" if isinstance(field.widget, forms.Select) else "form-control"


@login_required
def tax_review(request):
    business = request.business
    current = timezone.localdate().year
    form = TaxReviewFilter(request.GET or None, business=business, initial={"year": current})
    rows = []
    year = current
    if not form.is_bound or form.is_valid():
        filters = form.cleaned_data if form.is_bound else {}
        year = filters.get("year") or current
        vehicle = filters.get("vehicle")
        reason = filters.get("reason")
        report = build_schedule_c_report(business=business, year=year)
        results = report.vehicles
        ids = {
            posting.posting_id for result in results for posting in result.postings if vehicle.pk in posting.vehicle_ids
        } if vehicle else set()
        labels = dict(Vehicle.objects.filter(
            business=business, pk__in=[result.vehicle_id for result in results if result.vehicle_id],
        ).values_list("pk", "label"))
        for result in results:
            for item in result.review:
                if vehicle and result.vehicle_id != vehicle.pk and item.posting_id not in ids:
                    continue
                if reason and item.code != reason:
                    continue
                rows.append({
                    "item": item, "reason": REASON_LABELS.get(item.code, item.code),
                    "vehicle": labels.get(result.vehicle_id, "Rental" if result.attribution == "rental" else "Unassigned"),
                    "vehicle_id": result.vehicle_id, "annual_id": result.vehicle_year_id,
                })
        for item in report.capital.review:
            if vehicle and item.vehicle_id != vehicle.pk and item.posting_id not in ids:
                continue
            if reason and item.code != reason:
                continue
            rows.append({
                "item": item, "reason": REASON_LABELS[item.code], "asset_id": item.asset_id,
                "vehicle": labels.get(item.vehicle_id, "Equipment / capital"),
                "vehicle_id": item.vehicle_id,
            })
        for vehicle_id, item in report.book_issues:
            if vehicle and vehicle_id != vehicle.pk and item.posting_id not in ids:
                continue
            if reason and item.code != reason:
                continue
            rows.append({
                "item": item, "reason": REASON_LABELS[item.code], "vehicle": labels.get(vehicle_id, "Book reporting"),
                "vehicle_id": vehicle_id, "book_review": item.code == "ambiguous_book_journal",
            })
    summary = summarize_review(row["item"] for row in rows)
    return render(request, "reports/tax_review.html", {
        "form": form, "year": year, "summary": summary,
        "page": Paginator(rows, 25).get_page(request.GET.get("page")),
        "can_correct": equipment_role(request) in MANAGEMENT_ROLES,
    })
