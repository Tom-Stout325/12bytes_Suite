"""Explicit vehicle/year rate periods. An uncovered date has no applicable rate."""

from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.core.exceptions import ValidationError


def validate_periods(periods, year):
    previous_end = None
    if not isinstance(periods, list):
        raise ValidationError("Enter a list of mileage rate periods.")
    for period in periods:
        try:
            start, end = date.fromisoformat(period["start"]), date.fromisoformat(period["end"])
            rate = Decimal(period["rate"])
            if not rate.is_finite() or rate < 0 or rate >= 1000 or rate.as_tuple().exponent < -3:
                raise ValueError
        except (ValueError, TypeError, KeyError, InvalidOperation):
            raise ValidationError("Enter valid dates and a nonnegative rate with up to three decimal places.")
        if start.year != year or end.year != year or end < start:
            raise ValidationError("Each period must fall within the tax year, with its end on or after its start.")
        if previous_end and start <= previous_end:
            raise ValidationError("Mileage rate periods overlap or are out of order.")
        previous_end = end


def trip_rates(trips, periods, annual_rate):
    """Group (date, miles) into rate periods, then round each subtotal once."""
    groups = defaultdict(Decimal)
    missing = set()
    for day, miles in trips:
        key = ("", annual_rate)
        if periods:
            iso = day.isoformat()
            found = next((p for p in periods if p["start"] <= iso <= p["end"]), None)
            key = (f"{found['start']} – {found['end']}", Decimal(found["rate"])) if found else (iso, None)
        if miles is None:
            missing.add(key)
        groups[key] += miles or Decimal(0)
    return [
        (
            label,
            miles,
            rate,
            None
            if rate is None or (label, rate) in missing
            else (miles * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        )
        for (label, rate), miles in sorted(groups.items(), key=lambda item: item[0][0])
    ]


def mileage_total(rows):
    amounts = [amount for _, _, _, amount in rows]
    return None if None in amounts else sum(amounts, Decimal("0.00"))
