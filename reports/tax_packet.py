from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Q

from assets.models import Asset
from ledger.models import Transaction
from vehicles.models import Vehicle, VehicleMiles, VehicleYear
from vehicles.tax_calculation import ZERO

from .profit_loss import build_profit_loss_single
from .schedule_c import build_schedule_c_report
from .vehicle_tax_review import report_review_rows, summarize_review


@dataclass(frozen=True)
class TaxPacketOptions:
    include_transaction_detail: bool = False
    include_mileage_detail: bool = False


def is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def selected_year(request) -> int:
    today = date.today()
    try:
        year = int(request.GET.get("year") or today.year)
        return year if 1900 <= year <= 9998 else today.year
    except (TypeError, ValueError):
        return today.year


def year_choices() -> list[int]:
    today = date.today()
    return list(range(2023, today.year + 1))


def _company_context(request) -> dict:
    business = getattr(request, "business", None)
    company_profile = getattr(business, "company_profile", None) if business else None

    company_name = ""
    if company_profile:
        company_name = getattr(company_profile, "company_name", "") or getattr(company_profile, "name", "") or ""
    if not company_name and business:
        company_name = getattr(business, "name", "") or ""

    logo_src = None
    if company_profile and getattr(company_profile, "logo", None):
        try:
            url = company_profile.logo.url
            logo_src = request.build_absolute_uri(url) if url.startswith("/") else url
        except Exception:
            logo_src = None

    return {
        "business": business,
        "company_profile": company_profile,
        "company_name": company_name,
        "logo_src": logo_src,
    }


def _vehicle_year_rows(*, business, results):
    vehicles = Vehicle.objects.filter(
        business=business, pk__in=[result.vehicle_id for result in results if result.vehicle_id],
    ).in_bulk()
    return {
        "rows": [
            {
                "vehicle": vehicles.get(result.vehicle_id),
                "label": "Rental" if result.attribution == "rental" else "Unassigned",
                "result": result, "warnings": summarize_review(result.review),
                "method_label": VehicleYear.DeductionMethod(result.method).label if result.method else (
                    "Standalone rental" if result.attribution == "rental" else "No confirmed annual method"
                ),
                "business_use_pct": result.business_use_ratio * 100 if result.business_use_ratio is not None else None,
            }
            for result in results
        ],
        "total_business_miles": sum((result.business_miles for result in results), ZERO),
        "total_standard_deduction": sum((result.mileage_deduction or ZERO for result in results), ZERO),
        "total_actual_expenses": sum((result.recorded_expenses for result in results), ZERO),
        "total_selected_deduction": sum((result.allowable_expenses for result in results), ZERO),
    }


def legacy_section_179_rows(*, business, year: int):
    qs = (
        Asset.objects.filter(business=business)
        .filter(
            Q(placed_in_service_date__year=year) | Q(purchase_date__year=year)
        )
        .filter(
            Q(depreciation_method=Asset.DepreciationMethod.SECTION_179)
            | Q(section_179_amount__gt=0)
        )
        .order_by("placed_in_service_date", "purchase_date", "name")
    )

    rows = []
    total_section_179 = Decimal("0.00")
    for asset in qs:
        amount = asset.section_179_amount or Decimal("0.00")
        rows.append(
            {
                "asset": asset,
                "placed_in_service_date": asset.placed_in_service_date or asset.purchase_date,
                "cost_basis": asset.purchase_price or Decimal("0.00"),
                "section_179_amount": amount,
            }
        )
        total_section_179 += amount

    return {"rows": rows, "total_section_179": total_section_179}


def _transaction_detail_rows(*, business, year: int):
    qs = (
        Transaction.objects.filter(
            business=business,
            date__year=year,
            category__book_reports=True,
            subcategory__book_enabled=True,
        )
        .select_related("category", "subcategory", "vehicle", "job", "contact")
        .order_by("date", "id")
    )

    rows = []
    for tx in qs:
        amount = tx.effective_amount if hasattr(tx, "effective_amount") else (tx.amount or Decimal("0.00"))
        rows.append(
            {
                "date": tx.date,
                "description": tx.description,
                "category": getattr(tx.category, "name", ""),
                "subcategory": getattr(tx.subcategory, "name", ""),
                "vehicle": getattr(getattr(tx, "vehicle", None), "label", ""),
                "job": getattr(getattr(tx, "job", None), "label", "") or getattr(getattr(tx, "job", None), "job_number", ""),
                "contact": getattr(getattr(tx, "contact", None), "name", ""),
                "amount": amount,
                "is_refund": getattr(tx, "is_refund", False),
                "notes": getattr(tx, "notes", ""),
            }
        )
    return rows


def _mileage_detail_rows(*, business, year: int):
    qs = (
        VehicleMiles.objects.filter(business=business, date__year=year)
        .select_related("vehicle", "job", "invoice")
        .order_by("date", "id")
    )

    rows = []
    total_miles = Decimal("0.0")
    for entry in qs:
        miles = entry.total or Decimal("0.0")
        total_miles += miles
        rows.append(
            {
                "date": entry.date,
                "vehicle": getattr(entry.vehicle, "label", ""),
                "mileage_type": entry.get_mileage_type_display(),
                "begin": entry.begin,
                "end": entry.end,
                "total": miles,
                "job": getattr(getattr(entry, "job", None), "label", "") or getattr(getattr(entry, "job", None), "job_number", ""),
                "invoice": getattr(getattr(entry, "invoice", None), "invoice_number", ""),
                "notes": entry.notes,
            }
        )
    return {"rows": rows, "total_miles": total_miles}


def build_tax_packet_context(request, *, year: int, options: TaxPacketOptions, business=None, schedule=None) -> dict:
    business = business or getattr(request, "business", None)
    pl = build_profit_loss_single(business=business, year=year)
    schedule = schedule if schedule is not None else build_schedule_c_report(business=business, year=year)
    vehicle_summary = _vehicle_year_rows(business=business, results=schedule.vehicles)
    capital = schedule.capital
    section_179 = {
        "rows": capital.rows if capital else [],
        "total_section_179": sum((row["section_179_amount"] for row in capital.rows), ZERO) if capital else ZERO,
        "allowed": capital.allowable_amount if capital else ZERO,
        "total_allowable": sum(
            (row["allowable_amount"] for row in capital.rows if row["allowable_amount"] is not None),
            ZERO,
        ) if capital else ZERO,
    }

    vehicle_book = sum((row.book_visible_expenses for row in schedule.vehicles), ZERO)
    vehicle_tax = vehicle_summary["total_selected_deduction"]
    mileage = vehicle_summary["total_standard_deduction"]
    actual = sum((row.eligible_actual_expenses for row in schedule.vehicles), ZERO)
    separate = vehicle_tax - mileage - actual
    tax_revenue = schedule.net_revenue if schedule.net_revenue is not None else ZERO

    estimated = tax_revenue - schedule.total
    reconciliation = (
        ("Book revenue (net)", pl.net_sales), ("Book expenses", -pl.total_expenses),
        ("Book net profit", pl.net_profit), ("Tax revenue adjustment", tax_revenue - pl.net_sales),
        ("Nonvehicle expense adjustment", (pl.total_expenses - vehicle_book) - (schedule.total - vehicle_tax - section_179["allowed"])),
        ("Vehicle book expenses added back", vehicle_book), ("Standard mileage deductions", -mileage),
        ("Eligible actual vehicle deductions", -actual), ("Separately eligible vehicle deductions", -separate),
        ("Reconciled Section 179 in Schedule C", -section_179["allowed"]), ("Estimated taxable business profit", estimated),
    )
    review_rows = report_review_rows((schedule,))
    book_review = pl.review_count

    today = date.today()
    return {
        "selected_year": year,
        "year_choices": year_choices(),
        "as_of_date": today if year == today.year else date(year, 12, 31),
        "pl": pl,
        "schedule_lines": schedule.lines,
        "schedule_total": schedule.total,
        "tax_revenue": tax_revenue,
        "vehicle_summary": vehicle_summary,
        "section_179": section_179,
        "book_review": book_review,
        "tax_review_rows": review_rows,
        "provisional": bool(review_rows or book_review),
        "reconciliation": reconciliation,
        "estimated_taxable_business_income": estimated,
        "include_transaction_detail": options.include_transaction_detail,
        "include_mileage_detail": options.include_mileage_detail,
        "transaction_detail_rows": _transaction_detail_rows(business=business, year=year) if options.include_transaction_detail else [],
        "mileage_detail": _mileage_detail_rows(business=business, year=year) if options.include_mileage_detail else {"rows": [], "total_miles": ZERO},
        **(_company_context(request) if request is not None else {}),
    }
