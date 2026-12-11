"""Reconcile recorded Section 179 claims without calculating statutory eligibility."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import OuterRef, Q, Subquery

from assets.models import Asset
from ledger.equipment import AssetTransactionPurpose
from ledger.models import BookPostingReview, Category, Section179Review, SubCategory, Transaction, VehicleTaxClassification
from ledger.reporting_treatment import latest_book_reviews, review_is_current
from ledger.vehicle_tax_choices import VehicleTaxClass
from vehicles.models import VehicleYear
from vehicles.tax_calculation import ReviewItem, calculate_vehicle_tax

ZERO = Decimal("0.00")
DEPRECIATION = Category.ScheduleCLine.DEPRECIATION
BOOK = BookPostingReview.Treatment


@dataclass(frozen=True)
class CapitalReviewItem(ReviewItem):
    asset_id: int | None = None
    vehicle_id: int | None = None


@dataclass(frozen=True)
class CapitalTaxResult:
    rows: list
    review: list[CapitalReviewItem]
    excluded_ids: set[int]

    @property
    def allowable_amount(self):
        return sum((row["allowable_amount"] or ZERO for row in self.rows), ZERO)


def _is_supporting_source(source, book_reviews, vehicle_classes):
    review = book_reviews.get(source.pk)
    return (
        (review is None or review.treatment == BOOK.SECTION_179)
        and vehicle_classes.get(source.pk) in {None, VehicleTaxClass.SECTION_179}
        and source.trans_type in (Transaction.TransactionType.EXPENSE, Transaction.TransactionType.JOURNAL)
        and not source.is_refund
        and source.category.tax_reports and source.subcategory.tax_enabled
        and source.subcategory.deduction_rule != SubCategory.DeductionRule.NONDEDUCTIBLE
    )


def _claim_issues(asset, *, business, election, decision, candidates, book_reviews, vehicle_classes, cross_year):
    date = asset.placed_in_service_date
    if date is None:
        return "section179_service_date_missing"
    if date < asset.purchase_date:
        return "section179_service_date_invalid"
    vehicle = getattr(asset, "vehicle", None)
    if vehicle and (
        vehicle.business_id != business.pk or any(p.vehicle_id and p.vehicle_id != vehicle.pk for p in candidates)
    ):
        return "section179_vehicle_conflict"
    if not vehicle and any(p.vehicle_id or p.transport_type == "business_vehicle" for p in candidates):
        return "section179_vehicle_conflict"
    if vehicle:
        if not election:
            return "section179_vehicle_election_missing"
        if election == VehicleYear.DeductionMethod.STANDARD_MILEAGE:
            return "section179_smr_incompatible"
    if cross_year:
        return "section179_cross_year_source"
    if len(candidates) > 1:
        return "section179_multiple_sources"
    if decision is None:
        return "section179_eligibility_unverified"
    if decision.asset_context != Section179Review.context_for(asset) or decision.service_date != date:
        return "section179_stale_review"
    if decision.allowable_amount > ZERO and decision.allowable_amount > min(asset.section_179_amount or ZERO, asset.purchase_price):
        return "section179_amount_conflict"
    if not candidates:
        return "section179_source_conflict" if decision.posting_id else ""
    source = candidates[0]
    if not _is_supporting_source(source, book_reviews, vehicle_classes) or decision.posting_id != source.pk:
        return "section179_source_conflict"
    if decision.posting_context != VehicleTaxClassification.context_for(source):
        return "section179_stale_review"
    if source.amount != decision.allowable_amount:
        return "section179_amount_conflict"
    return ""


def reconcile_capital_tax(*, business, year, vehicle_results, claim_asset_id=None):
    book_reviews = {
        pk: review for pk, review in latest_book_reviews(
            business=business, date_from=date(year, 1, 1), date_to=date(year, 12, 31),
        ).items() if review_is_current(review)
    }
    vehicle_classes = {
        p.posting_id: p.classification for result in vehicle_results for p in result.postings
        if p.classification
    }
    depreciation_reviews = {
        pk for pk, review in book_reviews.items() if review.treatment in (BOOK.DEPRECIATION, BOOK.SECTION_179)
    }
    source_rows = Transaction.objects.filter(
        business=business, date__year=year,
        category__business=business, subcategory__business=business,
    ).filter(
        Q(pk__in=[
            pk for pk, classification in vehicle_classes.items() if classification in {
                VehicleTaxClass.DEPRECIATION, VehicleTaxClass.SECTION_179, VehicleTaxClass.BONUS,
            }
        ]) | Q(pk__in=depreciation_reviews)
        | Q(subcategory__schedule_c_line=DEPRECIATION)
        | Q(subcategory__schedule_c_line="", category__schedule_c_line=DEPRECIATION)
    ).exclude(trans_type__in=(Transaction.TransactionType.ASSET, Transaction.TransactionType.LIABILITY))
    if claim_asset_id is not None:
        source_rows = source_rows.filter(asset_id=claim_asset_id)
    sources = list(source_rows.select_related("asset", "subcategory", "category"))
    excluded = {p.pk for p in sources}
    review, rows = [], []
    claims = Asset.objects.filter(business=business)
    if claim_asset_id is not None:
        claims = claims.filter(pk=claim_asset_id)
    assets = list(claims.filter(
        Q(placed_in_service_date__year=year) | Q(placed_in_service_date__isnull=True, purchase_date__year=year),
    ).filter(Q(depreciation_method=Asset.DepreciationMethod.SECTION_179) | Q(section_179_amount__gt=0) | Q(section_179_amount__lt=0),
    ).select_related("vehicle").order_by("placed_in_service_date", "pk"))
    latest_claim = Section179Review.objects.filter(business=business, asset_id=OuterRef("asset_id")).order_by("-pk")
    decisions = {decision.asset_id: decision for decision in Section179Review.objects.filter(
        business=business, asset__in=assets, pk=Subquery(latest_claim.values("pk")[:1]),
    )}
    latest_book = BookPostingReview.objects.filter(business=business, posting_id=OuterRef("posting_id")).order_by("-pk")
    other_year_reviews = BookPostingReview.objects.filter(
        business=business, posting__business=business, posting__asset__in=assets,
        pk=Subquery(latest_book.values("pk")[:1]),
    ).exclude(posting__date__year=year).select_related("posting")
    conflicting_years = {
        row.posting.asset_id for row in other_year_reviews
        if row.treatment == BOOK.SECTION_179 and review_is_current(row)
    }
    elections = {result.vehicle_id: result.method for result in vehicle_results if result.vehicle_id}
    handled_sources = set()
    sources_by_asset = {}
    for source in sources:
        sources_by_asset.setdefault(source.asset_id, []).append(source)
    for asset in assets:
        vehicle = getattr(asset, "vehicle", None)
        vehicle_id = vehicle.pk if vehicle and vehicle.business_id == business.pk else None
        candidates = [
            source for source in sources_by_asset.get(asset.pk, ()) if not (source.pk in book_reviews and book_reviews[source.pk].treatment in (BOOK.DEPRECIATION, BOOK.BALANCE_SHEET))
            and vehicle_classes.get(source.pk) not in {VehicleTaxClass.DEPRECIATION, VehicleTaxClass.BONUS}
        ]
        handled_sources.update(source.pk for source in candidates)
        decision = decisions.get(asset.pk)
        issue = _claim_issues(
            asset, business=business, election=elections.get(vehicle_id), decision=decision,
            candidates=candidates, book_reviews=book_reviews, vehicle_classes=vehicle_classes,
            cross_year=asset.pk in conflicting_years,
        )
        if issue:
            review.append(CapitalReviewItem(issue, amount=asset.section_179_amount, asset_id=asset.pk, vehicle_id=vehicle_id))
        for source in candidates:
            if issue:
                review.append(CapitalReviewItem(issue, source.pk, source.effective_amount, asset.pk, vehicle_id))
        rows.append({
            "asset": asset, "placed_in_service_date": asset.placed_in_service_date,
            "cost_basis": asset.purchase_price, "section_179_amount": asset.section_179_amount or ZERO,
            "allowable_amount": None if issue else decision.allowable_amount,
            "source_posting_id": candidates[0].pk if not issue and candidates else None,
            "decision_id": decision.pk if decision else None, "issue": issue,
            "supporting_posting_ids": [
                source.pk for source in candidates
                if _is_supporting_source(source, book_reviews, vehicle_classes)
                and (not source.vehicle_id or source.vehicle_id == vehicle_id)
                and (source.transport_type != "business_vehicle" or vehicle_id is not None)
            ] if asset.placed_in_service_date else [],
        })

    if claim_asset_id is not None:
        return CapitalTaxResult(rows, review, excluded)

    for source in sources:
        if source.pk in handled_sources or not source.category.tax_reports or not source.subcategory.tax_enabled:
            continue
        if getattr(book_reviews.get(source.pk), "treatment", None) == BOOK.BALANCE_SHEET:
            continue
        asset_id = source.asset_id if source.asset and source.asset.business_id == business.pk else None
        vehicle_id = source.vehicle_id if source.vehicle_id in elections else None
        review.append(CapitalReviewItem("capital_posting_unverified", source.pk, source.effective_amount, asset_id, vehicle_id))

    for posting in Transaction.objects.filter(
        business=business, date__year=year, category__business=business, subcategory__business=business,
        category__tax_reports=True, subcategory__tax_enabled=True,
    ).filter(
        Q(pk__in=[pk for pk, decision in book_reviews.items() if decision.treatment in (BOOK.EXPENSE, BOOK.INCOME)])
        | Q(asset_transaction_purpose=AssetTransactionPurpose.DISPOSAL),
    ).select_related("asset"):
        if posting.pk not in excluded:
            code = "capital_disposal_review" if posting.asset_transaction_purpose == AssetTransactionPurpose.DISPOSAL else "book_journal_tax_unverified"
            asset_id = posting.asset_id if posting.asset and posting.asset.business_id == business.pk else None
            review.append(CapitalReviewItem(code, posting.pk, posting.effective_amount, asset_id, posting.vehicle_id))
            excluded.add(posting.pk)

    return CapitalTaxResult(rows, review, excluded)


def section179_asset_details(*, business, asset):
    """Read the current claim and selectable evidence through the report rules."""
    if asset.business_id != business.pk or not (
        asset.section_179_amount or asset.depreciation_method == Asset.DepreciationMethod.SECTION_179
    ):
        return None
    year = (asset.placed_in_service_date or asset.purchase_date).year
    result = reconcile_capital_tax(
        business=business, year=year, vehicle_results=calculate_vehicle_tax(business=business, year=year),
        claim_asset_id=asset.pk,
    )
    return result.rows[0] if result.rows else None
