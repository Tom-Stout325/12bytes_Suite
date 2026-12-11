"""Read-only comparison of the previous report paths with the shared vehicle service."""
from datetime import date
from decimal import Decimal

from django.db.models import Count, Sum
from ledger.models import Transaction
from ledger.reporting_treatment import SIGNED, book_postings

from reports.profit_loss import build_profit_loss_single
from reports.schedule_c import build_legacy_schedule_c_lines, build_schedule_c_report
from reports.tax_packet import TaxPacketOptions, legacy_section_179_rows, build_tax_packet_context
from vehicles.models import VehicleYear


def compare_vehicle_tax_reports(*, business, year):
    old_lines, old_expenses = build_legacy_schedule_c_lines(business=business, year=year)
    legacy_rows = {
        annual.vehicle_id: {
            "method": annual.deduction_method,
            "amount": annual.deduction_amount or Decimal("0.00"),
        }
        for annual in VehicleYear.objects.filter(business=business, vehicle__business=business, year=year)
    }
    report = build_schedule_c_report(business=business, year=year)
    packet = build_tax_packet_context(
        request=None, business=business, year=year, options=TaxPacketOptions(), schedule=report,
    )
    previous = build_profit_loss_single(business=business, year=year, legacy=True)
    prior_179 = legacy_section_179_rows(business=business, year=year)
    phase_d = build_schedule_c_report(business=business, year=year, reconcile_capital=False)
    included = book_postings(business=business, date_from=date(year, 1, 1), date_to=date(year, 12, 31)).values("pk")
    excluded = Transaction.objects.filter(
        business=business, date__year=year, category__book_reports=True, subcategory__book_enabled=True,
    ).exclude(pk__in=included).values("trans_type").annotate(count=Count("pk"), signed_amount=Sum(SIGNED)).order_by("trans_type")
    corrected = packet["pl"]
    return {
        "business_id": business.pk, "year": year,
        "legacy_expenses": old_expenses, "corrected_expenses": report.total,
        "legacy_packet_profit": previous.net_profit - sum((r["amount"] for r in legacy_rows.values()), Decimal("0.00")) - prior_179["total_section_179"],
        "previous_phase_6_1d_packet_profit": phase_d.net_revenue - phase_d.total,
        "previous_book": {"revenue": previous.net_sales, "expenses": previous.total_expenses, "profit": previous.net_profit},
        "corrected_book": {"revenue": corrected.net_sales, "expenses": corrected.total_expenses, "profit": corrected.net_profit},
        "excluded_book_posting_types": list(excluded),
        "book_review": [vars(item) for _, item in report.book_issues],
        "section179": {
            "previous_recorded": prior_179["total_section_179"],
            "previous_assignments": [
                {"asset_id": row["asset"].pk, "purchase_year": row["asset"].purchase_date.year,
                 "recorded_service_year": row["placed_in_service_date"].year} for row in prior_179["rows"]
            ],
            "allowed": report.capital.allowable_amount,
            "assignments": [
                {"asset_id": row["asset"].pk,
                 "service_year": row["placed_in_service_date"].year if row["placed_in_service_date"] else None,
                 "allowed": row["allowable_amount"], "source_posting_id": row["source_posting_id"],
                 "issue": row["issue"]} for row in report.capital.rows
            ],
            "review": [vars(item) for item in report.capital.review],
        },
        "corrected_packet_profit": packet["estimated_taxable_business_income"],
        "provisional": packet["provisional"],
        "corrected_reconciliation": dict(packet["reconciliation"]),
        "legacy_lines": {line.line: line.total for line in old_lines},
        "corrected_lines": {line.line: line.total for line in report.lines},
        "vehicles": [
            {
                "vehicle_id": result.vehicle_id, "attribution": result.attribution,
                "legacy": legacy_rows.get(result.vehicle_id), "method": result.method,
                "corrected_deduction": result.allowable_expenses,
                "corrected_schedule_c_lines": result.schedule_c_lines,
                "book_to_tax_adjustment": result.book_to_tax_adjustment,
                "unresolved": [vars(item) for item in result.review],
            } for result in report.vehicles
        ],
    }
