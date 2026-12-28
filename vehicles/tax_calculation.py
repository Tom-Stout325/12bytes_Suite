"""Read-only vehicle tax calculations for a single business and posting year."""
from collections import defaultdict
from datetime import date
from dataclasses import dataclass, field, replace
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Count, Max, OuterRef, Q, Subquery, Sum
from django.utils import timezone

from ledger.models import Category, SubCategory, Transaction, VehicleTaxClassification
from ledger.reporting_treatment import book_postings
from ledger.vehicle_tax_choices import VehicleTaxAllocation as Allocation, VehicleTaxClass as TaxClass
from vehicles.mileage_rates import mileage_total, trip_rates
from vehicles.models import Vehicle, VehicleLoanPayment, VehicleMiles, VehicleYear

ZERO = Decimal("0.00")
Method = VehicleYear.DeductionMethod
Line = Category.ScheduleCLine
COVERED = {TaxClass.OPERATING, TaxClass.LEASE}
DEPRECIATION = {TaxClass.DEPRECIATION, TaxClass.SECTION_179, TaxClass.BONUS}
LINES = {
    TaxClass.SHORT_RENTAL: Line.TRAVEL,
    TaxClass.OPERATING: Line.CAR_TRUCK, TaxClass.LEASE: Line.RENT_LEASE_VEHICLES,
    TaxClass.PARKING_TOLLS: Line.CAR_TRUCK, TaxClass.INTEREST: Line.INTEREST_OTHER,
    TaxClass.PROPERTY_TAX: Line.TAXES_LICENSES,
}


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class ReviewItem:
    code: str
    posting_id: int | None = None
    amount: Decimal | None = None


@dataclass(frozen=True)
class ClassifiedPosting:
    posting_id: int
    posting_type: str
    classification: str
    allocation: str
    source: str
    signed_amount: Decimal
    book_amount: Decimal
    allowable_amount: Decimal | None
    schedule_c_line: str = ""
    vehicle_ids: tuple[int, ...] = ()
    covered_by_mileage: bool = False
    business_percent: Decimal | None = None

    @property
    def covered_amount(self):
        if not self.covered_by_mileage:
            return ZERO
        if self.allocation == Allocation.PERCENT and self.business_percent is not None:
            return money(self.signed_amount * self.business_percent / 100)
        return self.signed_amount


@dataclass
class VehicleTaxResult:
    business_id: int
    year: int
    vehicle_id: int | None
    attribution: str = "vehicle"
    vehicle_year_id: int | None = None
    selected_method: str = ""
    method: str | None = None
    business_miles: Decimal = ZERO
    mileage_entry_count: int = 0
    logged_miles: Decimal = ZERO
    scheduled_interest: Decimal = ZERO
    total_miles: Decimal | None = None
    mileage_rate: Decimal | None = None
    rate_periods: list = field(default_factory=list)
    rate_rows: list = field(default_factory=list)
    business_use_ratio: Decimal | None = None
    allocation_source: str = "unavailable"
    interest_source: str = ""
    postings: list[ClassifiedPosting] = field(default_factory=list)
    review: list[ReviewItem] = field(default_factory=list)
    schedule_c_lines: dict[str, Decimal] = field(default_factory=dict)
    smr_covered_expenses: Decimal = ZERO
    eligible_actual_expenses: Decimal = ZERO
    personal_use_adjustment: Decimal = ZERO
    parking_and_tolls: Decimal = ZERO
    eligible_interest: Decimal = ZERO
    property_tax: Decimal = ZERO
    mileage_deduction: Decimal | None = None

    @property
    def recorded_expenses(self):
        return sum((p.signed_amount for p in self.postings if p.posting_type == Transaction.TransactionType.EXPENSE), ZERO)

    @property
    def book_visible_expenses(self):
        return sum((posting.book_amount for posting in self.postings), ZERO)

    @property
    def allowable_expenses(self):
        return sum(self.schedule_c_lines.values(), ZERO)

    @property
    def book_to_tax_adjustment(self):
        """Provisional adjustment to book profit when review items are outstanding."""
        return self.book_visible_expenses - self.allowable_expenses

    @property
    def unresolved_amount(self):
        return sum((item.amount for item in self.review if item.amount is not None), ZERO)

    def add_line(self, line, amount):
        self.schedule_c_lines[line] = self.schedule_c_lines.get(line, ZERO) + amount


def with_effective_decisions(queryset, business):
    # A newly saved default cannot rewrite an older entry.
    revisions = VehicleTaxClassification.objects.filter(business=business).order_by("-created_at", "-pk")
    return queryset.annotate(
        reviewed_id=Subquery(revisions.filter(posting_id=OuterRef("pk")).values("pk")[:1]),
        default_id=Subquery(revisions.filter(
            subcategory_id=OuterRef("subcategory_id"), effective_from__lte=OuterRef("date"),
            created_at__lte=OuterRef("created_at"),
        ).values("pk")[:1]),
    )


def _postings(business, year, *, posting_id=None, vehicle_id=None, include_ids=()):
    queryset = with_effective_decisions(Transaction.objects.filter(business=business, date__year=year), business)
    queryset = queryset.select_related("category", "subcategory", "asset__vehicle", "vehicle")
    if vehicle_id is not None:
        queryset = queryset.filter(Q(vehicle_id=vehicle_id) | Q(asset__vehicle__pk=vehicle_id))
    if posting_id is not None:
        queryset = queryset.filter(pk=posting_id)
    else:
        queryset = queryset.filter(Q(pk__in=include_ids) | Q(subcategory__requires_transport=True) |
            Q(vehicle__isnull=False) | Q(asset__vehicle__isnull=False) | ~Q(transport_type="")
            | Q(subcategory__requires_vehicle=True) | Q(reviewed_id__isnull=False) | Q(default_id__isnull=False)
            | Q(asset__isnull=True, subcategory__schedule_c_line=Line.CAR_TRUCK)
            | Q(asset__isnull=True, subcategory__schedule_c_line="", category__schedule_c_line=Line.CAR_TRUCK)
        )
    return list(queryset.order_by("date", "pk"))


def _vehicle_results(business, year, vehicle_ids, *, requested_vehicle_id=None):
    rows = VehicleYear.objects.filter(business=business, vehicle__business=business, year=year).select_related("vehicle__asset")
    if requested_vehicle_id is not None:
        rows = rows.filter(vehicle_id=requested_vehicle_id)
        if requested_vehicle_id not in vehicle_ids and Vehicle.objects.filter(
            business=business, pk=requested_vehicle_id,
        ).exists():
            vehicle_ids.add(requested_vehicle_id)
    annual = {row.vehicle_id: row for row in rows}
    vehicle_ids = vehicle_ids | annual.keys()
    trips = VehicleMiles.objects.filter(business=business, date__year=year, vehicle_id__in=vehicle_ids)
    latest = trips.filter(vehicle_id=OuterRef("vehicle_id"), end__isnull=False).order_by("-date", "-pk")
    totals = {r["vehicle_id"]: r for r in trips.values("vehicle_id").annotate(
        miles=Sum("total", filter=Q(mileage_type=VehicleMiles.MileageType.BUSINESS)),
        latest_end=Max(Subquery(latest.values("end")[:1])),
        count=Count("pk", filter=Q(mileage_type=VehicleMiles.MileageType.BUSINESS)),
        missing_distance=Count("pk", filter=Q(mileage_type=VehicleMiles.MileageType.BUSINESS, total__isnull=True)),
        logged=Sum("total"),
    )}
    period_trips = defaultdict(list)
    scheduled_ids = [row.vehicle_id for row in rows if row.mileage_rate_periods]
    if scheduled_ids:
        for vid, day, miles in trips.filter(vehicle_id__in=scheduled_ids, mileage_type=VehicleMiles.MileageType.BUSINESS).values_list("vehicle_id","date","total"):
            period_trips[vid].append((day, miles))
    results = {}
    for vehicle_id in sorted(vehicle_ids):
        row = annual.get(vehicle_id)
        trip = totals.get(vehicle_id, {})
        result = VehicleTaxResult(
            business.pk, year, vehicle_id, business_miles=trip.get("miles") or ZERO,
            mileage_entry_count=trip.get("count", 0),
            logged_miles=trip.get("logged") or ZERO,
        )
        results[vehicle_id] = result
        if row is None:
            result.review.append(ReviewItem("missing_vehicle_year"))
            continue
        result.vehicle_year_id = row.pk
        result.selected_method = row.deduction_method
        result.rate_periods = row.mileage_rate_periods
        result.mileage_rate = None if row.mileage_rate_periods else row.standard_mileage_rate
        if row.deduction_method_confirmed and row.deduction_method in Method.values:
            result.method = row.deduction_method
        else:
            result.review.append(ReviewItem("unconfirmed_election"))
        end = row.odometer_end
        source = "annual_odometer"
        if end is None and year == timezone.localdate().year:
            end = trip.get("latest_end")
            source = "provisional_odometer"
        if end is not None:
            result.total_miles = end - row.odometer_start
            if result.total_miles > ZERO and result.business_miles <= result.total_miles:
                result.business_use_ratio = result.business_miles / result.total_miles
                result.allocation_source = source
            elif result.total_miles < ZERO or result.business_miles > result.total_miles:
                result.review.append(ReviewItem("invalid_annual_mileage"))
        if result.method == Method.STANDARD_MILEAGE:
            asset = row.vehicle.asset
            service_date = asset.placed_in_service_date if asset else None
            if (asset and asset.business_id == business.pk and service_date and service_date.year == year
                    and (asset.section_179_amount or asset.depreciation_method == asset.DepreciationMethod.SECTION_179)):
                result.review.append(ReviewItem("incompatible_smr_asset_section_179"))
            if trip.get("missing_distance"):
                result.review.append(ReviewItem("missing_trip_distance"))
            if result.rate_periods:
                result.rate_rows = trip_rates(period_trips[vehicle_id], result.rate_periods, None)
                for period, _, rate, amount in result.rate_rows:
                    if amount is None:
                        result.review.append(ReviewItem("missing_period_rate" if rate is None else "missing_trip_distance"))
            elif result.mileage_rate is None:
                result.review.append(ReviewItem("missing_mileage_rate"))
            else:
                result.rate_rows = [("", result.business_miles, result.mileage_rate, money(result.business_miles * result.mileage_rate))]
            if not result.review:
                result.mileage_deduction = mileage_total(result.rate_rows)
                result.add_line(Line.CAR_TRUCK, result.mileage_deduction)
    return results, annual


def _classification(tx, revisions):
    reviewed = revisions.get(tx.reviewed_id)
    default = revisions.get(tx.default_id)
    if reviewed:
        if reviewed.posting_context != VehicleTaxClassification.context_for(tx):
            return "", "", "reviewed", "stale_posting_review"
        return reviewed.classification, reviewed.allocation, "reviewed", ""
    if default:
        return default.classification, default.allocation, "subcategory", ""
    return "", "", "", ""


def _attribution(tx, business_id, classification, allocation):
    if any(record.business_id != business_id for record in (tx.category, tx.subcategory, tx.vehicle, tx.asset) if record):
        return None, "unassigned", "inconsistent_business"
    if tx.subcategory.requires_transport and not tx.transport_type:
        return None, "unassigned", "missing_transport"
    if tx.vehicle_id and tx.transport_type == "rental_car":
        return None, "unassigned", "conflicting_rental_attribution"
    linked = getattr(tx.asset, "vehicle", None)
    if linked and linked.business_id != business_id:
        return None, "unassigned", "inconsistent_business"
    if tx.vehicle_id:
        if linked and linked.pk != tx.vehicle_id:
            return None, "unassigned", "conflicting_vehicle_asset"
        return tx.vehicle_id, "vehicle", ""
    if linked:
        return None, "unassigned", "asset_only_vehicle"
    if tx.transport_type == "rental_car" and not tx.asset_id:
        return None, "rental", ""
    if tx.transport_type == "personal_vehicle" and allocation == Allocation.PERSONAL:
        return None, "unassigned", ""
    if tx.transport_type == "personal_vehicle" and classification != TaxClass.PERSONAL:
        return None, "unassigned", "personal_vehicle_method_unknown"
    if classification in {TaxClass.PERSONAL, TaxClass.PRINCIPAL, TaxClass.ACQUISITION, TaxClass.REIMBURSEMENT}:
        return None, "unassigned", ""
    return None, "unassigned", "missing_vehicle"


def _candidate(tx, classification, source):
    if classification == TaxClass.NOT_APPLICABLE:
        return False
    # Existing standalone rental expenses already have a transport classification.
    # Explicit vehicle-tax settings take precedence and can require review.
    if tx.transport_type == "rental_car" and not (classification or source or tx.vehicle_id or tx.asset_id):
        return False
    return bool(
        classification or source == "reviewed" or tx.vehicle_id or getattr(tx.asset, "vehicle", None)
        or tx.transport_type or tx.subcategory.requires_vehicle or tx.subcategory.requires_transport
        or (not tx.asset_id and (tx.subcategory.schedule_c_line or tx.category.schedule_c_line) == Line.CAR_TRUCK)
    )


def _refund_issue(tx, attribution, decisions, facts, percentages):
    if not tx.is_refund:
        return ""
    decision = decisions.get(tx.reviewed_id)
    original = decision.original_posting if decision else None
    if original is None:
        return "refund_original_unresolved"
    if original.business_id != tx.business_id:
        return "inconsistent_business"
    if original.date.year != tx.date.year:
        return "cross_year_refund"
    original_fact = facts.get(original.pk)
    if not original_fact or original.date > tx.date or original_fact[:5] != attribution[:5] or original_fact[5] or percentages[original.pk] != percentages[tx.pk]:
        return "refund_classification_mismatch"
    return ""


def _tax_excluded_expense(tx):
    return (tx.trans_type == Transaction.TransactionType.EXPENSE and
            (not tx.category.tax_reports or not tx.subcategory.tax_enabled
             or tx.subcategory.deduction_rule == SubCategory.DeductionRule.NONDEDUCTIBLE))


def _allow(tx, result, classification, allocation, percent):
    if _tax_excluded_expense(tx):
        return ZERO, ""
    if not classification:
        if tx.trans_type == Transaction.TransactionType.ASSET:
            return ZERO, ""
        if tx.trans_type == Transaction.TransactionType.LIABILITY:
            return None, "liability_classification_unresolved"
        return None, "unclassified_vehicle_expense"
    if classification == TaxClass.REIMBURSEMENT:
        return None, "unresolved_reimbursement"
    if classification in DEPRECIATION or (
        (tx.subcategory.schedule_c_line or tx.category.schedule_c_line) == Line.DEPRECIATION
        and tx.trans_type in (Transaction.TransactionType.EXPENSE, Transaction.TransactionType.JOURNAL)
    ):
        return None, "incompatible_smr_depreciation" if result.method == Method.STANDARD_MILEAGE else "depreciation_review"
    if classification in {TaxClass.PRINCIPAL, TaxClass.ACQUISITION, TaxClass.PERSONAL} or allocation == Allocation.PERSONAL:
        if classification == TaxClass.PRINCIPAL and tx.trans_type == Transaction.TransactionType.EXPENSE:
            return None, "possible_mixed_loan_payment"
        return ZERO, ""
    if tx.trans_type != Transaction.TransactionType.EXPENSE:
        return None, "unexpected_posting_type"
    if tx.subcategory.deduction_rule != SubCategory.DeductionRule.FULL:
        return None, "conflicting_deduction_rule"
    if result.attribution == "vehicle" and not result.method:
        return None, "missing_or_unconfirmed_election"
    if classification == TaxClass.SHORT_RENTAL and result.attribution != "rental":
        return None, "unsupported_rental_classification"
    if result.attribution == "rental" and classification not in COVERED | {TaxClass.SHORT_RENTAL, TaxClass.PARKING_TOLLS}:
        return None, "unsupported_rental_classification"
    if classification in COVERED and result.method == Method.STANDARD_MILEAGE:
        return ZERO, "covered_by_standard_mileage"
    if allocation == Allocation.PERCENT and percent is not None:
        return money(tx.effective_amount * percent / 100), ""
    if allocation in {Allocation.ALLOCATED, Allocation.DIRECT}:
        return tx.effective_amount, ""
    if allocation == Allocation.ANNUAL and result.business_use_ratio is not None and classification != TaxClass.PARKING_TOLLS:
        amount = money(tx.effective_amount * result.business_use_ratio)
        result.personal_use_adjustment += tx.effective_amount - amount
        return amount, ""
    return None, "unresolved_business_allocation"


def _interest(result, annual, scheduled):
    interest = [p for p in result.postings if p.classification == TaxClass.INTEREST]
    ledger_allowed = sum((p.allowable_amount for p in interest if p.allowable_amount is not None), ZERO)
    manual = annual.annual_interest_paid if annual else None
    if not result.method:
        return
    if interest:
        if any(p.allowable_amount is None for p in interest):
            result.review.append(ReviewItem("interest_reconciliation_incomplete"))
            return
        if manual is not None and not (
            all(p.allocation == Allocation.ANNUAL and result.business_use_ratio is not None
                and p.allowable_amount == money(p.signed_amount * result.business_use_ratio) for p in interest)
            and manual == sum((p.signed_amount for p in interest), ZERO)
        ):
            result.review.extend(ReviewItem("interest_sources_conflict", p.posting_id, p.signed_amount) for p in interest)
            return
        result.eligible_interest = ledger_allowed
        result.interest_source = "ledger_reconciled" if manual is not None else "ledger"
    elif manual is not None:
        if manual and (result.business_use_ratio is None or any(p.allowable_amount is None for p in result.postings)):
            result.review.append(ReviewItem("manual_interest_requires_review"))
            return
        result.eligible_interest = money(manual * (result.business_use_ratio or ZERO))
        result.interest_source = "manual_paid_interest"
    elif scheduled:
        result.review.append(ReviewItem("scheduled_interest_unverified"))
    if result.interest_source:
        result.add_line(Line.INTEREST_OTHER, result.eligible_interest)


def calculate_vehicle_tax(*, business, year: int, vehicle_id: int | None = None, proposals=None) -> tuple[VehicleTaxResult, ...]:
    """Evaluate vehicle postings once and return vehicle, rental, and unassigned results."""
    requested_vehicle_id = vehicle_id
    proposals = proposals or {}
    postings = _postings(business, year, vehicle_id=requested_vehicle_id, include_ids=proposals)
    revision_ids = {pk for tx in postings for pk in (tx.reviewed_id, tx.default_id) if pk}
    revisions = VehicleTaxClassification.objects.filter(
        business=business, pk__in=revision_ids,
    ).select_related("original_posting").in_bulk()
    facts = {}
    sources = {}
    percentages = {}
    for tx in postings:
        proposal = proposals.get(tx.pk, {})
        if "vehicle" in proposal:
            tx.vehicle = proposal["vehicle"]
            tx.transport_type = "business_vehicle"
        classification, allocation, source, issue = _classification(tx, revisions)
        decision = revisions.get(tx.reviewed_id or tx.default_id)
        percentages[tx.pk] = decision.business_percent if decision else None
        if "classification" in proposal:
            classification, allocation, source, issue = proposal["classification"], proposal["allocation"], "reviewed", ""
            percentages[tx.pk] = proposal.get("business_percent")
        if not _candidate(tx, classification, source):
            continue
        vehicle_id, attribution, attribution_issue = _attribution(tx, business.pk, classification, allocation)
        facts[tx.pk] = (vehicle_id, attribution, classification, allocation, attribution_issue, issue)
        sources[tx.pk] = source

    results, annuals = _vehicle_results(
        business, year, {fact[0] for fact in facts.values() if fact[0]}, requested_vehicle_id=requested_vehicle_id,
    )
    booked = set(book_postings(
        business=business, date_from=date(year, 1, 1), date_to=date(year, 12, 31),
    ).filter(book_side=Category.CategoryType.EXPENSE, pk__in=facts).values_list("pk", flat=True)) if facts else set()
    other = {}
    for tx in postings:
        if tx.pk not in facts:
            continue
        vehicle_id, attribution, classification, allocation, attribution_issue, issue = facts[tx.pk]
        result = results[vehicle_id] if vehicle_id else other.setdefault(
            attribution, VehicleTaxResult(business.pk, year, None, attribution),
        )
        signed = tx.effective_amount
        book = signed if tx.pk in booked else ZERO
        if _tax_excluded_expense(tx) and not issue and attribution_issue != "inconsistent_business":
            attribution_issue = ""
        issue = issue or attribution_issue or _refund_issue(tx, facts[tx.pk], revisions, facts, percentages)
        allowed, issue = (None, issue) if issue else _allow(tx, result, classification, allocation, percentages[tx.pk])
        covered = issue == "covered_by_standard_mileage"
        if covered:
            issue = ""
        line = LINES.get(classification, "")
        if attribution == "rental" and classification in {TaxClass.OPERATING, TaxClass.SHORT_RENTAL}:
            line = Line.TRAVEL
        if issue:
            result.review.append(ReviewItem(issue, tx.pk, signed))
        if allowed is not None and line and classification != TaxClass.INTEREST:
            result.add_line(line, allowed)
            if classification in COVERED and result.method != Method.STANDARD_MILEAGE:
                result.eligible_actual_expenses += allowed
            elif classification == TaxClass.PARKING_TOLLS:
                result.parking_and_tolls += allowed
            elif classification == TaxClass.PROPERTY_TAX:
                result.property_tax += allowed
        related_vehicles = (tx.vehicle, getattr(tx.asset, "vehicle", None))
        vehicle_ids = tuple(sorted({
            vehicle.pk for vehicle in related_vehicles if vehicle and vehicle.business_id == business.pk
        }))
        posting = ClassifiedPosting(
            tx.pk, tx.trans_type, classification, allocation, sources[tx.pk],
            signed, book, allowed, line, vehicle_ids, covered, percentages[tx.pk],
        )
        result.postings.append(posting)
        result.smr_covered_expenses += posting.covered_amount

    scheduled = dict(VehicleLoanPayment.objects.filter(
        business=business, loan__business=business, loan__vehicle_id__in=results, payment_date__year=year,
    ).values("loan__vehicle_id").annotate(total=Sum("interest_amount")).values_list("loan__vehicle_id", "total"))
    for result_vehicle_id, result in results.items():
        result.scheduled_interest = scheduled.get(result_vehicle_id) or ZERO
        _interest(result, annuals.get(result_vehicle_id), result.scheduled_interest > ZERO)
        if result.allocation_source == "provisional_odometer" and (
            result.eligible_interest or any(
                posting.allocation == Allocation.ANNUAL and posting.allowable_amount
                for posting in result.postings
            )
        ):
            result.review.append(ReviewItem("provisional_business_use"))
        if result.method == Method.STANDARD_MILEAGE and result.smr_covered_expenses and not result.mileage_entry_count:
            result.review.append(ReviewItem("no_mileage_entries"))
            result.mileage_deduction = None
        if not result.interest_source:
            result.postings = [
                replace(p, allowable_amount=None)
                if p.classification == TaxClass.INTEREST and p.allowable_amount else p
                for p in result.postings
            ]
    if requested_vehicle_id is not None:
        vehicle = (results[requested_vehicle_id],) if requested_vehicle_id in results else ()
        return (*vehicle, *other.values())
    return (*results.values(), *other.values())


def posting_tax_summary(posting):
    """Describe the posting using the same treatment shown in annual and job reports."""
    sc = posting.subcategory
    if not sc or not (posting.vehicle_id or posting.asset_id or posting.transport_type or sc.requires_vehicle
                      or sc.requires_transport or sc.vehicle_tax_defaults.filter(business=posting.business).exists()
                      or posting.vehicle_tax_decisions.filter(business=posting.business).exists()):
        return ""
    from vehicles.tax_status import status_text

    for result in calculate_vehicle_tax(business=posting.business, year=posting.date.year):
        for item in result.postings:
            if item.posting_id != posting.pk:
                continue
            issue = next((r.code for r in result.review if r.posting_id == posting.pk), None)
            if issue:
                return status_text(issue)[0]
            label = TaxClass(item.classification).label
            if item.covered_by_mileage:
                return f"{label} · Covered by standard mileage."
            if item.allowable_amount is not None:
                return f"{label} · Separate deduction {item.allowable_amount:,.2f}."
            return label
    if posting.transport_type == "rental_car":
        return "Ordinary travel expense · Review the expense subcategory for its deduction rule."
    return ""
