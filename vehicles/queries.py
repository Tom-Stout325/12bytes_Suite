from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Sum

from ledger.models import Transaction
from ledger.reporting_treatment import SIGNED
from vehicles.models import VehicleYear
from vehicles.tax_calculation import calculate_vehicle_tax
from vehicles.tax_status import configuration_reason, status_text

ZERO = Decimal("0.0")
ONE_TENTH = Decimal("0.1")
ONE_HUNDREDTH = Decimal("0.01")


@dataclass(frozen=True)
class MileageYearSummary:
    year: int
    vehicle_id: int
    vehicle_year_id: int
    vehicle_label: str
    deduction_method: str
    deduction_method_label: str
    is_locked: bool
    odometer_start: Decimal
    odometer_end: Decimal | None
    total_miles: Decimal | None
    logged_miles_total: Decimal
    business_miles: Decimal
    other_miles: Decimal | None
    business_use_pct: Decimal | None
    standard_mileage_rate: Decimal | None
    standard_mileage_deduction: Decimal | None
    annual_interest_paid: Decimal | None
    generated_interest_paid: Decimal
    effective_annual_interest_paid: Decimal
    interest_source_label: str
    business_interest_amount: Decimal | None
    actual_expenses_total: Decimal
    actual_expenses_with_interest_total: Decimal
    deduction_amount: Decimal | None
    warnings: list[str]
    tax_provisional: bool
    eligible_actual_expenses: Decimal
    deduction_status: str
    mileage_rate_periods: list


def _q(value, quantum):
    if value is None:
        return None
    return Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP)


def get_yearly_mileage_summaries(*, business, year: int, vehicle_id: int | None = None):
    annuals = VehicleYear.objects.filter(
        business=business, vehicle__business=business, year=year,
    ).select_related("vehicle")
    if vehicle_id is not None:
        annuals = annuals.filter(vehicle_id=vehicle_id)
    annuals = list(annuals)
    if not annuals:
        return {}
    results = calculate_vehicle_tax(business=business, year=year, vehicle_id=vehicle_id)
    tax_results = {result.vehicle_id: result for result in results if result.vehicle_id is not None}
    recorded = dict(Transaction.objects.filter(
        business=business, vehicle_id__in=tax_results, date__year=year, trans_type=Transaction.TransactionType.EXPENSE,
    ).values("vehicle_id").annotate(total=Sum(SIGNED)).values_list("vehicle_id", "total"))
    return {
        annual.vehicle_id: _summary(annual, tax_results[annual.vehicle_id], recorded.get(annual.vehicle_id) or ZERO)
        for annual in annuals
    }


def get_yearly_mileage_summary(*, business, vehicle_id: int, year: int) -> MileageYearSummary:
    summaries = get_yearly_mileage_summaries(business=business, year=year, vehicle_id=vehicle_id)
    if vehicle_id not in summaries:
        raise VehicleYear.DoesNotExist("VehicleYear not found for business/year/vehicle.")
    return summaries[vehicle_id]


def _summary(vy, tax, recorded_expenses):
    from reports.vehicle_tax_review import REASON_LABELS

    warnings = list(dict.fromkeys(REASON_LABELS.get(item.code, item.code) for item in tax.review))
    if tax.allocation_source == "provisional_odometer":
        warnings.append("Current-year business use is based on a provisional odometer reading.")
    for period, _, rate, amount in tax.rate_rows:
        if period and rate is None:
            warnings.append(f"No mileage rate covers {period}. Review the annual rate schedule.")

    return MileageYearSummary(
        deduction_status=status_text(configuration_reason(tax) or next((r.code for r in tax.review), ""))[0] if tax.review else "",
        year=vy.year,
        vehicle_id=vy.vehicle_id,
        vehicle_year_id=vy.id,
        vehicle_label=vy.vehicle.label,
        deduction_method=tax.method or "",
        deduction_method_label=vy.DeductionMethod(tax.method).label if tax.method else "No confirmed annual method",
        is_locked=vy.is_locked,
        odometer_start=_q(vy.odometer_start, ONE_TENTH),
        odometer_end=_q(vy.odometer_start + tax.total_miles, ONE_TENTH) if tax.total_miles is not None else None,
        total_miles=_q(tax.total_miles, ONE_TENTH),
        logged_miles_total=_q(tax.logged_miles, ONE_TENTH) or ZERO,
        business_miles=_q(tax.business_miles, ONE_TENTH) or ZERO,
        other_miles=_q(max(tax.total_miles - tax.business_miles, ZERO), ONE_TENTH) if tax.total_miles is not None else None,
        business_use_pct=_q(tax.business_use_ratio * 100, ONE_HUNDREDTH) if tax.business_use_ratio is not None else None,
        standard_mileage_rate=tax.mileage_rate,
        mileage_rate_periods=tax.rate_rows if tax.rate_periods else [],
        standard_mileage_deduction=_q(tax.mileage_deduction, ONE_HUNDREDTH),
        annual_interest_paid=_q(vy.annual_interest_paid, ONE_HUNDREDTH),
        generated_interest_paid=tax.scheduled_interest,
        effective_annual_interest_paid=vy.annual_interest_paid if vy.annual_interest_paid is not None else tax.scheduled_interest,
        interest_source_label={"ledger": "Ledger", "ledger_reconciled": "Ledger reconciled to annual total",
                               "manual_paid_interest": "Declared annual interest"}.get(tax.interest_source, "—"),
        business_interest_amount=(
            None if not tax.eligible_interest and any("interest" in item.code for item in tax.review)
            else tax.eligible_interest
        ),
        actual_expenses_total=recorded_expenses,
        actual_expenses_with_interest_total=tax.eligible_actual_expenses + tax.eligible_interest,
        deduction_amount=None if tax.review and not tax.allowable_expenses else tax.allowable_expenses,
        warnings=warnings,
        tax_provisional=bool(tax.review),
        eligible_actual_expenses=tax.eligible_actual_expenses,
    )
