"""Equipment management totals from recorded ledger postings."""
from decimal import Decimal

from django.db.models import Case, Count, DecimalField, ExpressionWrapper, F, Q, Sum, When

from ledger.equipment import AssetTransactionPurpose as Purpose, OPERATING_PURPOSES, PURCHASE_POSTINGS
from ledger.models import Transaction


def linked_transactions(business):
    return Transaction.objects.filter(business=business, asset__business=business)


def signed_amount(prefix=""):
    amount = F(f"{prefix}amount")
    return Case(
        When(**{f"{prefix}is_refund": True}, then=-amount),
        default=amount,
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )


def operating_expense_filter(prefix=""):
    return Q(**{
        f"{prefix}asset_transaction_purpose__in": OPERATING_PURPOSES,
        f"{prefix}trans_type": Transaction.TransactionType.EXPENSE,
    })


def operating_expense_breakdown(transactions, *, year):
    return (
        transactions.filter(operating_expense_filter())
        .values("category__name", "subcategory__name")
        .annotate(
            selected_year=Sum(signed_amount(), filter=Q(date__year=year), default=0),
            lifetime=Sum(signed_amount()),
        )
        .order_by("category__name", "subcategory__name")
    )


def acquisition_filter(prefix=""):
    return Q(**{
        f"{prefix}asset_transaction_purpose": Purpose.ACQUISITION,
        f"{prefix}trans_type__in": PURCHASE_POSTINGS,
        f"{prefix}amount__gt": 0,
    })


def acquisition_reconciliation(asset):
    if not asset.acquisition_count:
        return {"status": "No acquisition transaction linked"}
    difference = (asset.linked_acquisitions - asset.purchase_price).quantize(Decimal("0.01"))
    if difference == 0:
        status = "Fully reconciled"
    elif difference < 0:
        status = "Partially reconciled"
    else:
        status = "Linked acquisition amount exceeds recorded purchase price"
    return {"status": status, "difference": difference}


def with_equipment_finances(equipment, *, business, year):
    prefix = "transactions__"
    related = Q(transactions__business=business)
    selected = Q(transactions__date__year=year)

    def match(purposes, postings):
        return related & Q(
            transactions__asset_transaction_purpose__in=purposes,
            transactions__trans_type__in=postings,
        )

    def total(criteria):
        return Sum(signed_amount(prefix), filter=criteria, default=0)

    operating = related & operating_expense_filter(prefix)
    capital = match((Purpose.CAPITAL_IMPROVEMENT,), PURCHASE_POSTINGS)
    acquisition = related & acquisition_filter(prefix)
    disposal = match((Purpose.DISPOSAL,), ("income",))
    unclassified = related & Q(transactions__asset_transaction_purpose=Purpose.UNCLASSIFIED)
    return equipment.annotate(
        year_operating=total(operating & selected),
        lifetime_operating=total(operating),
        year_improvements=total(capital & selected),
        lifetime_improvements=total(capital),
        linked_acquisitions=total(acquisition),
        acquisition_count=Count("transactions", filter=acquisition),
        linked_disposal=total(disposal),
        disposal_count=Count("transactions", filter=disposal),
        unclassified_count=Count("transactions", filter=unclassified),
        unclassified_amount=total(unclassified),
    ).annotate(
        ownership_cost=ExpressionWrapper(
            F("purchase_price") + F("lifetime_operating") + F("lifetime_improvements"),
            output_field=DecimalField(),
        )
    )


def equipment_portfolio(equipment):
    # The list renders these same annotated rows. Iteration shares its queryset cache.
    zero = Decimal("0")
    return {
        "active_count": sum(asset.currently_active for asset in equipment),
        "recorded_acquisition": sum((asset.purchase_price for asset in equipment), zero),
        "year_operating": sum((asset.year_operating for asset in equipment), zero),
        "ownership_cost": sum((asset.ownership_cost for asset in equipment), zero),
        "unclassified_count": sum(asset.unclassified_count for asset in equipment),
    }


def category_breakdown(transactions):
    return (
        transactions.values("category__name", "subcategory__name")
        .annotate(total=Sum(signed_amount()))
        .order_by("category__name", "subcategory__name")
    )
