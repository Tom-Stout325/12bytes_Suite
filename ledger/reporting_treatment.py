"""Read-only book reporting policy based on posted types and reviewed journals."""
from datetime import date

from django.db.models import Case, CharField, DecimalField, F, OuterRef, Q, Subquery, Value, When

from ledger.models import BookPostingReview, Category, Transaction, VehicleTaxClassification

T = Transaction.TransactionType
C = Category.CategoryType
Treatment = BookPostingReview.Treatment
RETURNS = Q(subcategory__schedule_c_line=Category.ScheduleCLine.RETURNS_ALLOWANCES) | Q(
    subcategory__schedule_c_line="", category__schedule_c_line=Category.ScheduleCLine.RETURNS_ALLOWANCES,
)
MONEY = DecimalField(max_digits=12, decimal_places=2)
SIGNED = Case(When(is_refund=True, then=-F("amount")), default=F("amount"), output_field=MONEY)


def latest_book_reviews(*, business, date_from, date_to):
    previous = BookPostingReview.objects.filter(
        business=business, posting_id=OuterRef("posting_id"),
    ).order_by("-pk")
    rows = BookPostingReview.objects.filter(
        business=business, posting__business=business, posting__date__range=(date_from, date_to),
        pk=Subquery(previous.values("pk")[:1]),
    ).select_related("posting")
    return {row.posting_id: row for row in rows}


def review_is_current(row):
    return row.posting_context == VehicleTaxClassification.context_for(row.posting)


def book_scope(*, business, date_from, date_to):
    return Transaction.objects.filter(
        business=business, date__range=(date_from, date_to),
        category__business=business, subcategory__business=business, subcategory__category__business=business,
        category__book_reports=True, subcategory__book_enabled=True,
    )


def book_postings(*, business, date_from, date_to, reviews=None):
    if reviews is None:
        reviews = latest_book_reviews(business=business, date_from=date_from, date_to=date_to)
    income, expenses = [], []
    for pk, row in reviews.items():
        if not review_is_current(row):
            continue
        if row.treatment == Treatment.INCOME:
            income.append(pk)
        elif row.treatment != Treatment.BALANCE_SHEET:
            expenses.append(pk)
    qs = book_scope(business=business, date_from=date_from, date_to=date_to)
    return qs.annotate(book_side=Case(
        When(Q(trans_type=T.INCOME, category__category_type=C.INCOME) | Q(trans_type=T.JOURNAL, pk__in=income), then=Value(C.INCOME)),
        When(Q(trans_type=T.EXPENSE, category__category_type=C.EXPENSE) | Q(trans_type=T.JOURNAL, pk__in=expenses), then=Value(C.EXPENSE)),
        default=Value(""), output_field=CharField(),
    )).exclude(book_side="")


def book_posting_issues(*, business, year, reviews=None):
    from vehicles.tax_calculation import ReviewItem

    dates = {"date_from": date(year, 1, 1), "date_to": date(year, 12, 31)}
    if reviews is None:
        reviews = latest_book_reviews(business=business, **dates)
    checked = [pk for pk, row in reviews.items() if review_is_current(row)]
    rows = book_scope(business=business, **dates).filter(
        Q(trans_type=T.JOURNAL) & ~Q(pk__in=checked)
        | Q(trans_type=T.INCOME) & ~Q(category__category_type=C.INCOME)
        | Q(trans_type=T.EXPENSE) & ~Q(category__category_type=C.EXPENSE),
    ).values_list("pk", "vehicle_id", "trans_type", "amount", "is_refund").order_by("date", "pk")
    for pk, vehicle_id, posting_type, amount, refund in rows:
        code = "ambiguous_book_journal" if posting_type == T.JOURNAL else "conflicting_book_posting_type"
        yield vehicle_id, ReviewItem(code, pk, -amount if refund else amount)
